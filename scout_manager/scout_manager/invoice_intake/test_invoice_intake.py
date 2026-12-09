import base64
import json
from types import SimpleNamespace
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from scout_manager.scout_manager.config.names import (
	DOCTYPE_INVOICE_INTAKE,
	DOCTYPE_INVOICE_INTAKE_SETTINGS,
	GROUP_COST_CENTER_FIELD,
	INVOICE_KEYWORDS_FIELD,
)
from scout_manager.scout_manager.invoice_intake import extractor, processor
from scout_manager.scout_manager.utils.cost_centers import get_unit_cost_centers

SENDER_EMAIL = "chef.intake@example.com"
SUPPLIER = "_Test Intake Chef"
OTHER_SUPPLIER = "_Test Intake Other Chef"
SUPPLIER_GROUP = "_Test Intake Leaders"
SHARED_EMAIL = "shared.intake@example.com"
FORWARDER_EMAIL = "groupe.intake@example.com"
STORE = "Épicerie du Coin"
ITEM = "_Test Intake Expense"
PROJECT_NAME = "_Test Intake Camp"


def _blank_pdf():
	"""A valid one-page PDF; the model is never called in these tests."""
	from io import BytesIO

	from pypdf import PdfWriter

	writer = PdfWriter()
	writer.add_blank_page(width=72, height=72)
	buffer = BytesIO()
	writer.write(buffer)
	return buffer.getvalue()


PDF_BYTES = _blank_pdf()


def _noise_jpeg():
	"""A real JPEG photo over MIN_IMAGE_BYTES, so it is not taken for a signature logo."""
	import os
	from io import BytesIO

	from PIL import Image

	buffer = BytesIO()
	Image.frombytes("RGB", (160, 160), os.urandom(160 * 160 * 3)).save(buffer, "JPEG", quality=95)
	return buffer.getvalue()


JPEG_BYTES = _noise_jpeg()


def make_flow_model(model_id, api_key="test-key"):
	"""A Flow Model with its own key, no Flow Provider: model_config reads the key from it."""
	title = f"Test {model_id}"
	if not frappe.db.exists("Flow Model", title):
		frappe.get_doc(
			{"doctype": "Flow Model", "title": title, "model_id": model_id, "api_key": api_key, "enabled": 1}
		).insert(ignore_permissions=True)
	return title


class FakeExtractor:
	"""Stands in for extract_invoice and returns the queued results in order."""

	def __init__(self, *results):
		self.results = list(results)
		self.calls = []

	def __call__(self, files, thread, choices, flow_model=None, received_on=None):
		self.calls.append(SimpleNamespace(files=files, thread=thread, choices=choices, flow_model=flow_model))
		return self.results.pop(0)


class TestInvoiceIntake(IntegrationTestCase):
	def setUp(self):
		self.company = frappe.get_all("Company", pluck="name", order_by="creation asc")[0]
		self.cost_center = get_unit_cost_centers(self.company)[0]["name"]
		self.project = self._ensure_project()
		self._ensure_suppliers()
		self._ensure_item()
		self._ensure_fiscal_year()

		for field, value in {
			"enabled": 1,
			"expense_item": ITEM,
			"default_company": self.company,
			"max_follow_ups": 2,
			"max_file_size_mb": 10,
			"model": None,
			"forwarding_addresses": FORWARDER_EMAIL,
			"taxes_and_charges": None,
			"untaxed_item_tax_template": None,
		}.items():
			frappe.db.set_single_value(DOCTYPE_INVOICE_INTAKE_SETTINGS, field, value)
		frappe.clear_document_cache(DOCTYPE_INVOICE_INTAKE_SETTINGS, DOCTYPE_INVOICE_INTAKE_SETTINGS)

		self.sent = []
		self.alerts = []
		patchers = [
			patch.object(
				processor.messages, "_send", side_effect=lambda intake, settings, body: self.sent.append(body)
			),
			patch.object(
				processor.messages,
				"notify_treasurer",
				side_effect=lambda intake, reason: self.alerts.append(reason),
			),
		]
		for patcher in patchers:
			patcher.start()
			self.addCleanup(patcher.stop)

	# fixtures

	def _ensure_project(self):
		name = frappe.db.get_value("Project", {"project_name": PROJECT_NAME, "company": self.company})
		if name:
			return name
		return (
			frappe.get_doc(
				{
					"doctype": "Project",
					"project_name": PROJECT_NAME,
					"company": self.company,
					"status": "Open",
				}
			)
			.insert()
			.name
		)

	def _ensure_suppliers(self):
		"""Two leaders: SENDER_EMAIL is on the first one's contact, SHARED_EMAIL on both."""
		if not frappe.db.exists("Supplier Group", SUPPLIER_GROUP):
			frappe.get_doc(
				{
					"doctype": "Supplier Group",
					"supplier_group_name": SUPPLIER_GROUP,
					"parent_supplier_group": frappe.get_all(
						"Supplier Group", filters={"is_group": 1}, pluck="name"
					)[0],
				}
			).insert()
		frappe.db.set_value("Supplier Group", SUPPLIER_GROUP, GROUP_COST_CENTER_FIELD, self.cost_center)
		for supplier, emails in ((SUPPLIER, (SENDER_EMAIL, SHARED_EMAIL)), (OTHER_SUPPLIER, (SHARED_EMAIL,))):
			if frappe.db.exists("Supplier", supplier):
				continue
			frappe.get_doc(
				{
					"doctype": "Supplier",
					"supplier_name": supplier,
					"supplier_type": "Individual",
					"supplier_group": SUPPLIER_GROUP,
				}
			).insert()
			frappe.get_doc(
				{
					"doctype": "Contact",
					"first_name": supplier,
					"email_ids": [
						{"email_id": email, "is_primary": index == 0} for index, email in enumerate(emails)
					],
					"links": [{"link_doctype": "Supplier", "link_name": supplier}],
				}
			).insert()

	def _ensure_item(self):
		if frappe.db.exists("Item", ITEM):
			return
		expense_account = frappe.db.get_value(
			"Account", {"company": self.company, "root_type": "Expense", "is_group": 0}, "name"
		)
		frappe.get_doc(
			{
				"doctype": "Item",
				"item_code": ITEM,
				"item_group": frappe.get_all("Item Group", filters={"is_group": 0}, pluck="name")[0],
				"stock_uom": "Nos",
				"is_stock_item": 0,
				"item_defaults": [{"company": self.company, "expense_account": expense_account}],
			}
		).insert()

	def use_tax_template(self):
		"""TPS 5% and TVQ 9.975% to expense accounts, as while the group does not claim them.

		One account per tax: ERPNext keys an item's tax rates by account, so two taxes on one
		account would charge the same rate twice.
		"""
		company_abbr = frappe.get_cached_value("Company", self.company, "abbr")
		accounts = {}
		for label in ("TPS", "TVQ"):
			accounts[label] = f"_Test Intake Unclaimed {label} - {company_abbr}"
			if not frappe.db.exists("Account", accounts[label]):
				frappe.get_doc(
					{
						"doctype": "Account",
						"account_name": f"_Test Intake Unclaimed {label}",
						"company": self.company,
						"parent_account": frappe.db.get_value(
							"Account",
							{"company": self.company, "root_type": "Expense", "is_group": 1},
							"name",
						),
						"account_type": "Tax",
					}
				).insert()
		template = f"_Test Intake Taxes - {company_abbr}"
		if not frappe.db.exists("Purchase Taxes and Charges Template", template):
			frappe.get_doc(
				{
					"doctype": "Purchase Taxes and Charges Template",
					"title": "_Test Intake Taxes",
					"company": self.company,
					"taxes": [
						{
							"charge_type": "On Net Total",
							"account_head": accounts[label],
							"rate": rate,
							"description": label,
						}
						for label, rate in (("TPS", 5), ("TVQ", 9.975))
					],
				}
			).insert()
		untaxed = f"_Test Intake Untaxed - {company_abbr}"
		if not frappe.db.exists("Item Tax Template", untaxed):
			frappe.get_doc(
				{
					"doctype": "Item Tax Template",
					"title": "_Test Intake Untaxed",
					"company": self.company,
					"taxes": [{"tax_type": account, "tax_rate": 0} for account in accounts.values()],
				}
			).insert()
		frappe.db.set_single_value(DOCTYPE_INVOICE_INTAKE_SETTINGS, "taxes_and_charges", template)
		frappe.db.set_single_value(DOCTYPE_INVOICE_INTAKE_SETTINGS, "untaxed_item_tax_template", untaxed)
		frappe.clear_document_cache(DOCTYPE_INVOICE_INTAKE_SETTINGS, DOCTYPE_INVOICE_INTAKE_SETTINGS)
		return template, untaxed, accounts

	def _ensure_fiscal_year(self):
		from frappe.utils import add_days, add_years, getdate, today

		if frappe.db.exists(
			"Fiscal Year",
			{"year_start_date": ["<=", today()], "year_end_date": [">=", today()], "disabled": 0},
		):
			return
		last_end = frappe.db.get_value("Fiscal Year", {}, "year_end_date", order_by="year_end_date desc")
		start = add_days(last_end, 1) if last_end else getdate(today()).replace(month=1, day=1)
		frappe.get_doc(
			{
				"doctype": "Fiscal Year",
				"year": f"_Test Intake {start}",
				"year_start_date": start,
				"year_end_date": add_days(add_years(start, 1), -1),
				"companies": [{"company": self.company}],
			}
		).insert()

	def make_intake(
		self, sender=SENDER_EMAIL, attach=True, text="Voici la facture de l'épicerie pour le camp."
	):
		intake = frappe.get_doc(
			{"doctype": DOCTYPE_INVOICE_INTAKE, "sender": sender, "subject": "Facture épicerie camp"}
		).insert(ignore_permissions=True)
		self.receive(intake, text, attach=attach)
		return intake.name

	def receive(self, intake, text, attach=False, sender=None, photos=()):
		"""An email from the leader; photos are file names attached as JPEG photos."""
		communication = frappe.get_doc(
			{
				"doctype": "Communication",
				"communication_type": "Communication",
				"communication_medium": "Email",
				"sent_or_received": "Received",
				"sender": sender or intake.sender,
				"subject": intake.subject,
				"content": text,
				"reference_doctype": DOCTYPE_INVOICE_INTAKE,
				"reference_name": intake.name,
			}
		).insert(ignore_permissions=True)
		if attach:
			frappe.get_doc(
				{
					"doctype": "File",
					"file_name": f"facture-{frappe.generate_hash(length=6)}.pdf",
					"attached_to_doctype": "Communication",
					"attached_to_name": communication.name,
					"is_private": 1,
					"content": PDF_BYTES,
				}
			).insert(ignore_permissions=True)
		for file_name in photos:
			frappe.get_doc(
				{
					"doctype": "File",
					"file_name": file_name,
					"attached_to_doctype": "Communication",
					"attached_to_name": communication.name,
					"is_private": 1,
					"content": JPEG_BYTES,
				}
			).insert(ignore_permissions=True)
		# Make the next communication strictly newer for "latest received" lookups.
		frappe.db.set_value(
			"Communication",
			communication.name,
			"creation",
			frappe.utils.add_to_date(frappe.utils.now_datetime(), seconds=len(self.sent) + 1),
			update_modified=False,
		)
		return communication

	def receipt(self, **overrides):
		receipt = {
			"supplier_name": STORE,
			"supplier_tax_id": "123456789RT0001",
			"bill_no": f"T-{frappe.generate_hash(length=8)}",
			"bill_date": "2026-11-20",
			"currency": "CAD",
			"grand_total": 114.98,
			"gst_amount": 5.0,
			"qst_amount": 9.98,
			"items": [{"description": "Épicerie pour le camp", "amount": 114.98, "taxable": False}],
			"attachment": 1,
		}
		receipt.update(overrides)
		return receipt

	def extraction(self, receipts=None, description="Épicerie pour le camp", **overrides):
		"""One receipt by default; receipt fields in overrides go to that receipt."""
		receipt_keys = set(extractor.RECEIPT_SCHEMA["properties"])
		result = {
			"is_invoice": True,
			"receipts": receipts
			or [self.receipt(**{key: value for key, value in overrides.items() if key in receipt_keys})],
			"description": description,
			"project": self.project,
			"project_to_create": None,
			"cost_center": self.cost_center,
			"notes": "",
		}
		result.update({key: value for key, value in overrides.items() if key not in receipt_keys})
		return result

	def process(self, intake, fake):
		processor.process_intake(intake, extractor=fake)
		return frappe.get_doc(DOCTYPE_INVOICE_INTAKE, intake)

	# processing

	def test_unknown_sender_is_rejected_without_reply(self):
		fake = FakeExtractor()
		intake = self.process(self.make_intake(sender="stranger@example.com"), fake)

		self.assertEqual(intake.status, "Rejected")
		self.assertEqual(fake.calls, [])
		self.assertEqual(self.sent, [])

	def test_complete_invoice_creates_draft_purchase_invoice(self):
		fake = FakeExtractor(self.extraction())
		intake = self.process(self.make_intake(), fake)

		self.assertEqual(intake.status, "Created", intake.review_reason or intake.error)
		pi = frappe.get_doc("Purchase Invoice", intake.purchase_invoice)
		self.assertEqual(pi.docstatus, 0)
		self.assertEqual(pi.supplier, SUPPLIER)
		self.assertEqual(pi.project, self.project)
		self.assertEqual(pi.cost_center, self.cost_center)
		# Taxes included, all to expense: no tax lines added on top.
		self.assertEqual(pi.grand_total, 114.98)
		self.assertEqual(pi.taxes, [])
		# The leader is the supplier; the store goes in the description.
		self.assertEqual(pi.items[0].description, f"{STORE} — Épicerie pour le camp")
		self.assertIn(STORE, pi.remarks)
		self.assertTrue(
			frappe.db.exists("File", {"attached_to_doctype": "Purchase Invoice", "attached_to_name": pi.name})
		)
		self.assertEqual(intake.gst_amount, 5.0)
		self.assertEqual(intake.qst_amount, 9.98)
		self.assertEqual(intake.submitted_by, SUPPLIER)
		self.assertEqual(len(self.sent), 1)
		self.assertIn("approbation", self.sent[0])
		self.assertIn(f"Projet : {PROJECT_NAME}", self.sent[0])
		self.assertIn("mal classé", self.sent[0])
		self.assertEqual(fake.calls[0].files[0].media_type, "application/pdf")

	def test_sender_email_in_capitals_finds_supplier(self):
		fake = FakeExtractor(self.extraction())
		intake = self.process(self.make_intake(sender=SENDER_EMAIL.upper()), fake)

		self.assertEqual(intake.supplier, SUPPLIER)

	def test_model_setting_reaches_extractor(self):
		model = make_flow_model("mistral/mistral-medium-latest")
		frappe.db.set_single_value(DOCTYPE_INVOICE_INTAKE_SETTINGS, "model", model)
		frappe.clear_document_cache(DOCTYPE_INVOICE_INTAKE_SETTINGS, DOCTYPE_INVOICE_INTAKE_SETTINGS)
		fake = FakeExtractor(self.extraction())
		self.process(self.make_intake(), fake)

		self.assertEqual(fake.calls[0].flow_model, model)

	def test_missing_project_is_asked_then_answer_completes(self):
		name = self.make_intake()
		fake = FakeExtractor(self.extraction(project=None), self.extraction(project=self.project))

		intake = self.process(name, fake)
		self.assertEqual(intake.status, "Awaiting Info")
		self.assertEqual(intake.missing_fields, "project")
		self.assertEqual(intake.follow_up_count, 1)
		self.assertIn("pas dans la liste", self.sent[0])
		self.assertIn(PROJECT_NAME, self.sent[0])
		# The unit already read is shown, so the leader can correct it.
		self.assertIn("Je l'ai classée ainsi", self.sent[0])
		self.assertIn("mal classé", self.sent[0])

		self.receive(intake, "projet 1")
		intake = self.process(name, fake)
		self.assertEqual(intake.status, "Created", intake.review_reason or intake.error)
		self.assertEqual(intake.project, self.project)
		self.assertEqual(fake.calls[1].thread[-1].text.split("\n\n", 1)[1], "projet 1")

	def test_new_project_goes_to_treasurer(self):
		fake = FakeExtractor(self.extraction(project=None, project_to_create="Camp d'été 2027"))
		intake = self.process(self.make_intake(), fake)

		self.assertEqual(intake.status, "Needs Review")
		self.assertEqual(intake.project_to_create, "Camp d'été 2027")
		self.assertIn("Camp d'été 2027", intake.review_reason)
		self.assertEqual(self.sent, [])
		self.assertEqual(len(self.alerts), 1)

		intake.project = self.project
		intake.save()
		self.assertIsNone(intake.project_to_create)
		self.assertTrue(intake.create_purchase_invoice())

	def test_project_is_required_for_purchase_invoice(self):
		fake = FakeExtractor(self.extraction(project=None))
		intake = self.process(self.make_intake(), fake)
		self.assertEqual(intake.status, "Awaiting Info")

		with self.assertRaises(frappe.ValidationError):
			intake.create_purchase_invoice()

	def test_same_email_is_not_processed_twice(self):
		name = self.make_intake()
		fake = FakeExtractor(self.extraction(project=None))
		self.process(name, fake)
		self.process(name, fake)

		self.assertEqual(len(fake.calls), 1)
		self.assertEqual(len(self.sent), 1)

	def test_no_usable_answer_goes_to_treasurer(self):
		name = self.make_intake()
		fake = FakeExtractor(*(self.extraction(project=None) for _ in range(3)))
		intake = self.process(name, fake)
		for answer in ("je sais pas", "bof"):
			self.receive(intake, answer)
			intake = self.process(name, fake)

		self.assertEqual(intake.status, "Needs Review")
		self.assertEqual(intake.follow_up_count, 2)
		self.assertEqual(len(self.sent), 2)
		self.assertEqual(len(self.alerts), 1)

	def test_cost_center_defaults_to_supplier_group_unit(self):
		fake = FakeExtractor(self.extraction(cost_center=None))
		intake = self.process(self.make_intake(), fake)

		self.assertEqual(intake.cost_center, self.cost_center)

	def test_address_of_several_suppliers_goes_to_treasurer(self):
		fake = FakeExtractor(self.extraction())
		intake = self.process(self.make_intake(sender=SHARED_EMAIL), fake)

		self.assertEqual(intake.status, "Needs Review")
		self.assertIn(OTHER_SUPPLIER, intake.review_reason)
		self.assertIsNone(intake.supplier)
		self.assertIsNone(intake.purchase_invoice)
		self.assertEqual(len(self.alerts), 1)

	def test_disabled_supplier_is_rejected(self):
		frappe.db.set_value("Supplier", SUPPLIER, "disabled", 1)
		self.addCleanup(frappe.db.set_value, "Supplier", SUPPLIER, "disabled", 0)
		intake = self.process(self.make_intake(), FakeExtractor())

		self.assertEqual(intake.status, "Rejected")

	def test_invented_picks_are_dropped(self):
		fake = FakeExtractor(self.extraction(project="PROJ-DOES-NOT-EXIST"))
		intake = self.process(self.make_intake(), fake)

		self.assertEqual(intake.supplier, SUPPLIER)
		self.assertIsNone(intake.project)
		self.assertEqual(intake.status, "Awaiting Info")

	def test_duplicate_supplier_invoice_goes_to_treasurer(self):
		first = self.extraction()
		self.process(self.make_intake(), FakeExtractor(first))

		intake = self.process(self.make_intake(), FakeExtractor(self.extraction(bill_no=first["receipts"][0]["bill_no"])))
		self.assertEqual(intake.status, "Needs Review")
		self.assertIn("Already recorded", intake.review_reason)

	def test_missing_attachment_is_asked(self):
		fake = FakeExtractor()
		intake = self.process(self.make_intake(attach=False), fake)

		self.assertEqual(intake.status, "Awaiting Info")
		self.assertEqual(fake.calls, [])
		self.assertIn("joignant", self.sent[0])

	def test_extraction_error_marks_intake(self):
		def failing(*args, **kwargs):
			raise extractor.ExtractionError("The model declined to read this invoice")

		processor.process_intake(self.make_intake(), extractor=failing)
		intake = frappe.get_last_doc(DOCTYPE_INVOICE_INTAKE)

		self.assertEqual(intake.status, "Error")
		self.assertIn("declined", intake.error)
		# A first failure leaves the email unread for the hourly retry.
		self.assertFalse(intake.last_processed_communication)

	def test_failed_intake_is_retried_once_then_marked_read(self):
		def failing(*args, **kwargs):
			raise extractor.ExtractionError("overloaded")

		name = self.make_intake()
		processor.process_intake(name, extractor=failing)
		frappe.db.set_value(
			DOCTYPE_INVOICE_INTAKE,
			name,
			"modified",
			frappe.utils.add_to_date(frappe.utils.now_datetime(), hours=-2),
			update_modified=False,
		)
		with patch.object(processor.frappe, "enqueue") as enqueue:
			processor.retry_failed_intakes()
		self.assertIn(name, [call.kwargs["intake"] for call in enqueue.call_args_list])

		processor.process_intake(name, extractor=failing)
		intake = frappe.get_doc(DOCTYPE_INVOICE_INTAKE, name)
		self.assertEqual(intake.status, "Error")
		self.assertTrue(intake.last_processed_communication)

	def test_negative_total_goes_to_treasurer(self):
		fake = FakeExtractor(self.extraction(grand_total=-20))
		intake = self.process(self.make_intake(), fake)

		self.assertEqual(intake.status, "Needs Review")
		self.assertIn("not positive", intake.review_reason)

	def test_email_from_another_address_is_ignored(self):
		name = self.make_intake()
		intake = frappe.get_doc(DOCTYPE_INVOICE_INTAKE, name)
		self.receive(intake, "projet 2, unité 3", attach=True, sender="intruder@example.com")
		fake = FakeExtractor(self.extraction())
		self.process(name, fake)

		texts = [message.text for message in fake.calls[0].thread]
		self.assertFalse(any("projet 2" in text for text in texts))
		self.assertEqual(len(fake.calls[0].files), 1)

	def test_ambiguous_date_is_read_in_the_plausible_order(self):
		from datetime import date

		received = date(2026, 11, 29)
		# 06/11/26 read as June 11, sent on November 29: it was November 6.
		self.assertEqual(processor.plausible_bill_date(date(2026, 6, 11), received), date(2026, 11, 6))
		# Already plausible, or no swap possible or plausible: kept as read.
		self.assertEqual(processor.plausible_bill_date(date(2026, 11, 6), received), date(2026, 11, 6))
		self.assertEqual(processor.plausible_bill_date(date(2026, 5, 20), received), date(2026, 5, 20))
		self.assertEqual(processor.plausible_bill_date(date(2026, 3, 4), received), date(2026, 3, 4))

	def test_thread_text_keeps_line_breaks(self):
		self.assertEqual(
			processor.html_to_text("Choisis :<br>1. Camp 2026<br/>2. Souper &amp; danse"),
			"Choisis :\n1. Camp 2026\n2. Souper & danse",
		)

	def test_project_keywords_reach_the_model(self):
		frappe.db.set_value("Project", self.project, INVOICE_KEYWORDS_FIELD, "matériel de réunion")
		projects = processor.load_choices(self.company).projects

		self.assertIn(
			{"name": self.project, "project_name": PROJECT_NAME, "keywords": "matériel de réunion"}, projects
		)
		self.assertIn("matériel de réunion", extractor.context_text([], extractor.Choices(projects=projects)))

	def test_correction_after_creation_moves_draft_purchase_invoice(self):
		other_project = frappe.get_doc(
			{
				"doctype": "Project",
				"project_name": f"_Test Intake {frappe.generate_hash(length=6)}",
				"company": self.company,
			}
		).insert()
		name = self.make_intake()
		fake = FakeExtractor(self.extraction(), self.extraction(project=other_project.name))
		intake = self.process(name, fake)
		self.assertEqual(intake.status, "Created")

		self.receive(intake, f"Non, c'est pour {other_project.project_name}")
		intake = self.process(name, fake)

		self.assertEqual(intake.project, other_project.name)
		pi = frappe.get_doc("Purchase Invoice", intake.purchase_invoice)
		self.assertEqual(pi.project, other_project.name)
		self.assertEqual(pi.items[0].project, other_project.name)
		self.assertIn("corrigé", self.sent[-1])

	def test_reply_after_creation_without_change_sends_nothing(self):
		name = self.make_intake()
		fake = FakeExtractor(self.extraction(), self.extraction())
		intake = self.process(name, fake)
		self.receive(intake, "Merci!")
		self.process(name, fake)

		self.assertEqual(len(fake.calls), 2)
		self.assertEqual(len(self.sent), 1)

	def test_old_receipt_with_company_payment_terms(self):
		"""A receipt older than the company's payment terms still makes a draft."""
		if not frappe.db.exists("Payment Terms Template", "_Test Intake 30 days"):
			frappe.get_doc(
				{
					"doctype": "Payment Terms Template",
					"template_name": "_Test Intake 30 days",
					"terms": [
						{
							"invoice_portion": 100,
							"due_date_based_on": "Day(s) after invoice date",
							"credit_days": 30,
						}
					],
				}
			).insert()
		previous = frappe.db.get_value("Company", self.company, "payment_terms")
		frappe.db.set_value("Company", self.company, "payment_terms", "_Test Intake 30 days")
		self.addCleanup(frappe.db.set_value, "Company", self.company, "payment_terms", previous)
		bill_date = frappe.utils.add_months(frappe.utils.today(), -5)
		intake = self.process(self.make_intake(), FakeExtractor(self.extraction(bill_date=bill_date)))

		self.assertEqual(intake.status, "Created", intake.review_reason or intake.error)
		due_date = frappe.db.get_value("Purchase Invoice", intake.purchase_invoice, "due_date")
		self.assertEqual(
			frappe.utils.getdate(due_date), frappe.utils.getdate(frappe.utils.add_days(bill_date, 30))
		)

	def test_store_alone_when_items_not_read(self):
		intake = self.process(self.make_intake(), FakeExtractor(self.extraction(description="")))
		pi = frappe.get_doc("Purchase Invoice", intake.purchase_invoice)

		self.assertEqual(pi.items[0].description, STORE)

	def test_partial_receipt_is_the_scouts_part_only(self):
		fake = FakeExtractor(self.extraction(grand_total=4.59, description="Sacs Ziploc"))
		intake = self.process(self.make_intake(text="Seulement les sacs Ziploc sont pour les scouts."), fake)

		self.assertEqual(intake.status, "Created", intake.review_reason or intake.error)
		self.assertEqual(
			frappe.db.get_value("Purchase Invoice", intake.purchase_invoice, "grand_total"), 4.59
		)
		self.assertIn("seulement les sacs ziploc", fake.calls[0].thread[0].text.lower())

	def test_forwarded_email_pays_back_the_original_sender(self):
		forward = (
			"Pour les castors<br><br>---------- Forwarded message ---------<br>"
			f"De&nbsp;: <strong>Chef</strong> &lt;<a href='mailto:{SENDER_EMAIL.upper()}'>{SENDER_EMAIL.upper()}</a>&gt;"
			"<br>Date: ven. 6 nov. 2026<br>Subject: Facture<br>"
		)
		fake = FakeExtractor(self.extraction())
		intake = self.process(self.make_intake(sender=FORWARDER_EMAIL, text=forward), fake)

		self.assertEqual(intake.status, "Created", intake.review_reason or intake.error)
		self.assertEqual(intake.original_sender, SENDER_EMAIL)
		self.assertEqual(intake.supplier, SUPPLIER)
		self.assertEqual(intake.submitted_by, SUPPLIER)

	def test_forward_from_unknown_address_goes_to_treasurer(self):
		forward = "---------- Forwarded message ---------<br>From: Someone &lt;someone@example.com&gt;"
		intake = self.process(self.make_intake(sender=FORWARDER_EMAIL, text=forward), FakeExtractor())

		self.assertEqual(intake.status, "Needs Review")
		self.assertIn("someone@example.com", intake.review_reason)
		self.assertEqual(self.sent, [])

	def test_forwarded_sender_reads_common_headers(self):
		self.assertEqual(
			processor.forwarded_sender(
				"-----Message d'origine-----<br>De : Chef Test &lt;Chef@Example.com&gt;<br>Envoyé : lundi"
			),
			"chef@example.com",
		)
		self.assertEqual(
			processor.forwarded_sender("Begin forwarded message:<br><br>From: a@b.ca<br>Subject: x"), "a@b.ca"
		)
		self.assertIsNone(processor.forwarded_sender("Voici ma facture, de : moi"))

	def test_erpnext_computes_taxes_on_taxable_lines_only(self):
		self.use_tax_template()
		items = [
			{"description": "Sacs Ziploc", "amount": 4.0, "taxable": True},
			{"description": "Pain", "amount": 3.0, "taxable": False},
		]
		fake = FakeExtractor(self.extraction(grand_total=7.60, gst_amount=0.2, qst_amount=0.4, items=items))
		intake = self.process(self.make_intake(), fake)

		self.assertEqual(intake.status, "Created", intake.review_reason or intake.error)
		pi = frappe.get_doc("Purchase Invoice", intake.purchase_invoice)
		self.assertEqual([row.description for row in pi.items], [f"{STORE} — Sacs Ziploc", f"{STORE} — Pain"])
		self.assertEqual([row.tax_amount for row in pi.taxes], [0.2, 0.4])
		self.assertEqual(pi.grand_total, 7.6)
		self.assertEqual(
			{(row.cost_center, row.project) for row in pi.taxes}, {(self.cost_center, self.project)}
		)

	def test_several_receipts_make_one_purchase_invoice(self):
		self.use_tax_template()
		receipts = [
			self.receipt(
				supplier_name="Canadian Tire",
				bill_no="72",
				bill_date="2026-11-06",
				grand_total=16.64,
				gst_amount=0.72,
				qst_amount=1.44,
				items=[
					{"description": "Brochettes", "amount": 4.49, "taxable": True},
					{"description": "Copeaux pommier", "amount": 9.99, "taxable": True},
				],
			),
			self.receipt(
				supplier_name="Maxi",
				bill_no="158982",
				bill_date="2026-11-06",
				grand_total=15.76,
				gst_amount=None,
				qst_amount=None,
				items=[
					{"description": "Saucisses", "amount": 6.58, "taxable": False},
					{"description": "Pains à saucisse", "amount": 9.18, "taxable": False},
				],
			),
			self.receipt(
				supplier_name="Marché Tradition",
				bill_no=None,
				bill_date="2026-11-20",
				grand_total=7.60,
				gst_amount=None,
				qst_amount=None,
				items=[{"description": "Épicerie", "amount": 7.60, "taxable": False}],
			),
		]
		fake = FakeExtractor(self.extraction(receipts=receipts, description="Épicerie pour réunion"))
		intake = self.process(self.make_intake(), fake)

		self.assertEqual(intake.status, "Created", intake.review_reason or intake.error)
		self.assertEqual(intake.grand_total, 40.0)
		self.assertEqual(intake.gst_amount, 0.72)
		self.assertEqual(intake.qst_amount, 1.44)
		self.assertEqual(str(intake.bill_date), "2026-11-20")
		self.assertEqual(intake.bill_no, "72 / 158982")
		self.assertEqual(intake.supplier_name_raw, "Canadian Tire, Maxi, Marché Tradition")
		pi = frappe.get_doc("Purchase Invoice", intake.purchase_invoice)
		self.assertEqual(
			[row.description for row in pi.items],
			[
				"Canadian Tire — Brochettes",
				"Canadian Tire — Copeaux pommier",
				"Maxi — Saucisses",
				"Maxi — Pains à saucisse",
				"Marché Tradition — Épicerie",
			],
		)

	def test_photo_with_several_receipts_is_asked_again(self):
		intake = frappe.get_doc(
			{"doctype": DOCTYPE_INVOICE_INTAKE, "sender": SENDER_EMAIL, "subject": "Remboursement"}
		).insert(ignore_permissions=True)
		self.receive(intake, "Voici mes reçus", photos=["deux-recus.jpg", "tradition.jpg"])
		side_by_side = self.extraction(
			receipts=[
				self.receipt(supplier_name="Canadian Tire", attachment=1),
				self.receipt(supplier_name="Maxi", attachment=1),
				self.receipt(supplier_name="Marché Tradition", attachment=2),
			]
		)
		retaken = self.extraction(
			receipts=[
				self.receipt(supplier_name="Canadian Tire", attachment=1),
				self.receipt(supplier_name="Maxi", attachment=2),
				self.receipt(supplier_name="Marché Tradition", attachment=3),
			]
		)
		fake = FakeExtractor(side_by_side, retaken)
		intake = self.process(intake.name, fake)

		self.assertEqual(intake.status, "Awaiting Info")
		self.assertEqual(intake.follow_up_count, 1)
		self.assertTrue(intake.retake_after)
		self.assertEqual(len(self.sent), 1)
		self.assertIn("« deux-recus.jpg » montre plusieurs reçus", self.sent[0])
		self.assertNotIn("tradition.jpg", self.sent[0])
		self.assertIn("un reçu par photo", self.sent[0])
		self.assertIn("remplaceront", self.sent[0])

		self.receive(intake, "Les voici", photos=["ct.jpg", "maxi.jpg", "tradition-2.jpg"])
		intake = self.process(intake.name, fake)

		self.assertEqual(intake.status, "Created", intake.review_reason or intake.error)
		self.assertEqual(
			[file.file_name for file in fake.calls[1].files], ["ct.jpg", "maxi.jpg", "tradition-2.jpg"]
		)
		attached = frappe.get_all(
			"File",
			filters={"attached_to_doctype": "Purchase Invoice", "attached_to_name": intake.purchase_invoice},
			pluck="file_name",
		)
		self.assertEqual(sorted(attached), ["ct.jpg", "maxi.jpg", "tradition-2.jpg"])

	def test_pdf_with_several_invoices_is_kept(self):
		receipts = [self.receipt(attachment=1), self.receipt(supplier_name="Maxi", attachment=1)]
		intake = self.process(self.make_intake(), FakeExtractor(self.extraction(receipts=receipts)))

		self.assertEqual(intake.status, "Created", intake.review_reason or intake.error)

	def test_receipt_without_date_asks_for_it(self):
		intake = frappe.get_doc(
			{"doctype": DOCTYPE_INVOICE_INTAKE, "sender": SENDER_EMAIL, "subject": "Remboursement"}
		).insert(ignore_permissions=True)
		self.receive(intake, "Voici mon reçu", photos=["tradition.jpg"])
		fake = FakeExtractor(
			self.extraction(receipts=[self.receipt(supplier_name="Marché Tradition", bill_date=None)]),
			self.extraction(receipts=[self.receipt(supplier_name="Marché Tradition", bill_date="2026-11-06")]),
		)
		intake = self.process(intake.name, fake)

		self.assertEqual(intake.status, "Awaiting Info")
		self.assertIn("date du reçu de Marché Tradition ne se voit pas", self.sent[0])
		self.assertIn("écris-la simplement dans ta réponse", self.sent[0])
		self.assertIn("<b>toutes</b> les photos", self.sent[0])

		# An answer without photos is read with the photos already sent.
		self.receive(intake, "C'était le 6 novembre")
		intake = self.process(intake.name, fake)

		self.assertEqual(intake.status, "Created", intake.review_reason or intake.error)
		self.assertEqual([file.file_name for file in fake.calls[1].files], ["tradition.jpg"])
		self.assertEqual(str(intake.bill_date), "2026-11-06")

	def three_receipts_one_undated(self):
		"""An intake with three photos, one receipt each; the second has no date."""
		intake = frappe.get_doc(
			{"doctype": DOCTYPE_INVOICE_INTAKE, "sender": SENDER_EMAIL, "subject": "Remboursement"}
		).insert(ignore_permissions=True)
		self.receive(intake, "Voici mes reçus", photos=["ct.jpg", "maxi.jpg", "tradition.jpg"])
		receipts = [
			self.receipt(supplier_name="Canadian Tire", attachment=1),
			self.receipt(supplier_name="Maxi", attachment=2, bill_date=None),
			self.receipt(supplier_name="Marché Tradition", attachment=3),
		]
		return intake, self.extraction(receipts=receipts)

	def test_retake_with_fewer_photos_goes_to_treasurer(self):
		intake, undated = self.three_receipts_one_undated()
		fake = FakeExtractor(undated, self.extraction(receipts=[self.receipt(supplier_name="Maxi")]))
		intake = self.process(intake.name, fake)
		self.assertEqual(intake.status, "Awaiting Info")
		self.assertEqual(intake.photos_before_retake, 3)

		# Only the photo asked about: the other two receipts would be left out.
		self.receive(intake, "La voici", photos=["maxi-2.jpg"])
		intake = self.process(intake.name, fake)

		self.assertEqual(intake.status, "Needs Review")
		self.assertIn("1 files sent again after the retake request, 3 before", intake.review_reason)
		self.assertFalse(intake.purchase_invoice)

	def test_answer_with_signature_logo_keeps_the_photos(self):
		intake, undated = self.three_receipts_one_undated()
		fake = FakeExtractor(undated, self.extraction(receipts=[self.receipt(attachment=n) for n in (1, 2, 3)]))
		intake = self.process(intake.name, fake)

		answer = self.receive(intake, "La date est le 3 novembre")
		frappe.get_doc(
			{
				"doctype": "File",
				"file_name": "logo.png",
				"attached_to_doctype": "Communication",
				"attached_to_name": answer.name,
				"is_private": 1,
				"content": b"\x89PNG small logo",
			}
		).insert(ignore_permissions=True)
		intake = self.process(intake.name, fake)

		self.assertEqual(intake.status, "Created", intake.review_reason or intake.error)
		self.assertEqual(
			[file.file_name for file in fake.calls[1].files], ["ct.jpg", "maxi.jpg", "tradition.jpg"]
		)

	def test_retake_marks_the_email_read_not_one_received_meanwhile(self):
		intake, undated = self.three_receipts_one_undated()
		read_email = processor._latest_received_communication(intake.name)

		def extractor_while_an_email_arrives(*args, **kwargs):
			self.receive(intake, "Toutes les photos", photos=["ct-2.jpg", "maxi-2.jpg", "tradition-2.jpg"])
			return undated

		intake = self.process(intake.name, extractor_while_an_email_arrives)

		self.assertEqual(intake.status, "Awaiting Info")
		self.assertEqual(intake.retake_after, read_email)
		fake = FakeExtractor(self.extraction(receipts=[self.receipt(attachment=n) for n in (1, 2, 3)]))
		intake = self.process(intake.name, fake)
		self.assertEqual(intake.status, "Created", intake.review_reason or intake.error)
		self.assertEqual(
			[file.file_name for file in fake.calls[0].files], ["ct-2.jpg", "maxi-2.jpg", "tradition-2.jpg"]
		)

	def test_more_files_than_read_goes_to_treasurer(self):
		intake = frappe.get_doc(
			{"doctype": DOCTYPE_INVOICE_INTAKE, "sender": SENDER_EMAIL, "subject": "Remboursement"}
		).insert(ignore_permissions=True)
		self.receive(intake, "Voici", photos=[f"recu-{n}.jpg" for n in range(1, 7)])
		fake = FakeExtractor(self.extraction())
		intake = self.process(intake.name, fake)

		self.assertEqual(intake.status, "Needs Review")
		self.assertIn(f"6 files: only the first {processor.MAX_FILES} were read", intake.review_reason)
		self.assertEqual(len(fake.calls[0].files), processor.MAX_FILES)

	def test_forced_reprocess_does_not_ask_for_retake(self):
		intake, undated = self.three_receipts_one_undated()
		intake.db_set("status", "Needs Review")
		processor.process_intake(intake.name, force=True, extractor=FakeExtractor(undated))
		intake = frappe.get_doc(DOCTYPE_INVOICE_INTAKE, intake.name)

		self.assertEqual(intake.status, "Needs Review")
		self.assertIn("No date on the receipt of Maxi", intake.review_reason)
		self.assertEqual(self.sent, [])

	def test_pdf_without_date_goes_to_treasurer(self):
		receipts = [self.receipt(), self.receipt(supplier_name="Maxi", bill_date=None)]
		intake = self.process(self.make_intake(), FakeExtractor(self.extraction(receipts=receipts)))

		self.assertEqual(intake.status, "Needs Review")
		self.assertIn("No date on the receipt of Maxi", intake.review_reason)
		self.assertEqual(self.sent, [])

	def test_retake_without_follow_ups_left_goes_to_treasurer(self):
		frappe.db.set_single_value(DOCTYPE_INVOICE_INTAKE_SETTINGS, "max_follow_ups", 0)
		frappe.clear_document_cache(DOCTYPE_INVOICE_INTAKE_SETTINGS, DOCTYPE_INVOICE_INTAKE_SETTINGS)
		intake = frappe.get_doc(
			{"doctype": DOCTYPE_INVOICE_INTAKE, "sender": SENDER_EMAIL, "subject": "Remboursement"}
		).insert(ignore_permissions=True)
		self.receive(intake, "Voici", photos=["deux-recus.jpg"])
		receipts = [self.receipt(attachment=1), self.receipt(supplier_name="Maxi", attachment=1)]
		intake = self.process(intake.name, FakeExtractor(self.extraction(receipts=receipts)))

		self.assertEqual(intake.status, "Needs Review")
		self.assertIn("Several receipts on deux-recus.jpg", intake.review_reason)
		self.assertEqual(self.sent, [])

	def test_receipt_without_total_goes_to_treasurer(self):
		receipts = [self.receipt(), self.receipt(supplier_name="Maxi", grand_total=None)]
		intake = self.process(self.make_intake(), FakeExtractor(self.extraction(receipts=receipts)))

		self.assertEqual(intake.status, "Needs Review")
		self.assertIn("Total not read", intake.review_reason)

	def test_total_far_from_receipt_goes_to_treasurer(self):
		self.use_tax_template()
		items = [{"description": "Sacs Ziploc", "amount": 4.0, "taxable": True}]
		intake = self.process(self.make_intake(), FakeExtractor(self.extraction(grand_total=20, items=items)))

		self.assertEqual(intake.status, "Needs Review")
		self.assertIn("differs from the receipt total", intake.review_reason)
		with self.assertRaises(frappe.ValidationError):
			intake.create_purchase_invoice()

	def test_items_are_needed_with_tax_template(self):
		self.use_tax_template()
		intake = self.process(self.make_intake(), FakeExtractor(self.extraction(items=[])))

		self.assertEqual(intake.status, "Needs Review")
		self.assertIn("Items not read", intake.review_reason)

	def test_settings_need_an_untaxed_template_zeroing_every_tax_account(self):
		_template, _untaxed, accounts = self.use_tax_template()
		settings = frappe.get_doc(DOCTYPE_INVOICE_INTAKE_SETTINGS)
		settings.untaxed_item_tax_template = None
		with self.assertRaises(frappe.ValidationError):
			settings.save()

		# Zeroes TPS only: TVQ would still be charged on untaxed lines.
		other = frappe.get_doc(
			{
				"doctype": "Item Tax Template",
				"title": f"_Test Intake TPS Only {frappe.generate_hash(length=4)}",
				"company": self.company,
				"taxes": [{"tax_type": accounts["TPS"], "tax_rate": 0}],
			}
		).insert()
		settings.untaxed_item_tax_template = other.name
		with self.assertRaises(frappe.ValidationError):
			settings.save()

	def test_settings_refuse_two_taxes_on_one_account(self):
		_template, _untaxed, accounts = self.use_tax_template()
		shared = frappe.get_doc(
			{
				"doctype": "Purchase Taxes and Charges Template",
				"title": f"_Test Intake Shared {frappe.generate_hash(length=4)}",
				"company": self.company,
				"taxes": [
					{
						"charge_type": "On Net Total",
						"account_head": accounts["TPS"],
						"rate": rate,
						"description": label,
					}
					for label, rate in (("TPS", 5), ("TVQ", 9.975))
				],
			}
		).insert()
		settings = frappe.get_doc(DOCTYPE_INVOICE_INTAKE_SETTINGS)
		settings.taxes_and_charges = shared.name
		with self.assertRaises(frappe.ValidationError):
			settings.save()

	def test_unit_keywords_reach_the_model(self):
		frappe.db.set_value("Cost Center", self.cost_center, INVOICE_KEYWORDS_FIELD, "castors")
		units = processor.load_choices(self.company).cost_centers

		self.assertIn("castors", [unit.get("keywords") for unit in units if unit["name"] == self.cost_center])

	def test_treasurer_creates_invoice_after_setting_supplier(self):
		fake = FakeExtractor(self.extraction())
		intake = self.process(self.make_intake(sender=SHARED_EMAIL), fake)
		self.assertEqual(intake.status, "Needs Review")

		intake.supplier = SUPPLIER
		intake.save()
		pi_name = intake.create_purchase_invoice()

		self.assertEqual(frappe.db.get_value("Purchase Invoice", pi_name, "supplier"), SUPPLIER)
		self.assertEqual(frappe.db.get_value(DOCTYPE_INVOICE_INTAKE, intake.name, "status"), "Created")


FULL_EXTRACTION = {
	"is_invoice": True,
	"receipts": [
		{
			"supplier_name": "Épicerie",
			"supplier_tax_id": None,
			"bill_no": "42",
			"bill_date": "2026-11-20",
			"currency": "CAD",
			"grand_total": 12.5,
			"gst_amount": None,
			"qst_amount": None,
			"items": [{"description": "Épicerie", "amount": 12.5, "taxable": False}],
			"attachment": 1,
		}
	],
	"description": "Épicerie",
	"project": None,
	"project_to_create": None,
	"cost_center": None,
	"notes": "",
}


CLAUDE = extractor.ModelChoice(extractor.PROVIDER_CLAUDE, "claude-opus-5-5")
MISTRAL = extractor.ModelChoice(extractor.PROVIDER_MISTRAL, "mistral-medium-latest")


class TestFlowModel(IntegrationTestCase):
	def test_resolves_provider_bare_model_and_key(self):
		choice = extractor.resolve_model(make_flow_model("mistral/mistral-medium-latest", "k-mistral"))
		self.assertEqual(choice, extractor.ModelChoice("mistral", "mistral-medium-latest", "k-mistral"))

	def test_other_provider_is_rejected(self):
		with self.assertRaises(extractor.ExtractionError):
			extractor.resolve_model(make_flow_model("openai/gpt-5"))

	def test_unknown_extra_params_are_refused(self):
		mistral = make_flow_model("mistral/mistral-small-latest", "k-mistral")
		frappe.db.set_value("Flow Model", mistral, "extra_params", '{"model": "mistral-large-4"}')
		frappe.clear_document_cache("Flow Model", mistral)
		with self.assertRaisesRegex(extractor.ExtractionError, "model are not used"):
			extractor.resolve_model(mistral)

		claude = make_flow_model("anthropic/claude-haiku-5-5", "k-claude")
		frappe.db.set_value("Flow Model", claude, "extra_params", '{"effort": "low", "max_tokens": 100}')
		frappe.clear_document_cache("Flow Model", claude)
		with self.assertRaisesRegex(extractor.ExtractionError, "max_tokens are not used"):
			extractor.resolve_model(claude)

	def test_no_model_is_an_extraction_error(self):
		with self.assertRaises(extractor.ExtractionError):
			extractor.resolve_model(None)


class TestExtractorRequest(IntegrationTestCase):
	def test_files_become_document_and_image_blocks(self):
		files = [
			extractor.InvoiceFile("a.pdf", "application/pdf", b"%PDF"),
			extractor.InvoiceFile("b.jpg", "image/jpeg", b"\xff\xd8"),
		]
		thread = [extractor.ThreadMessage(True, "2026-11-20", "Voici la facture")]
		blocks = extractor.build_user_content(files, thread, extractor.Choices(projects=[{"name": "P1"}]))

		self.assertEqual([block["type"] for block in blocks], ["document", "image", "text"])
		self.assertEqual(base64.standard_b64decode(blocks[0]["source"]["data"]), b"%PDF")
		self.assertIn('"P1"', blocks[2]["text"])
		self.assertIn('<email from="leader"', blocks[2]["text"])

	def test_schema_requires_every_property(self):
		for schema in (extractor.EXTRACTION_SCHEMA, extractor.RECEIPT_SCHEMA):
			self.assertEqual(sorted(schema["required"]), sorted(schema["properties"]))
			self.assertFalse(schema["additionalProperties"])

	def _fake_client(self, stop_reason, text):
		response = SimpleNamespace(stop_reason=stop_reason, content=[SimpleNamespace(type="text", text=text)])
		self.requests = []

		def create(**kwargs):
			self.requests.append(kwargs)
			return response

		return SimpleNamespace(beta=SimpleNamespace(messages=SimpleNamespace(create=create)))

	def test_extract_invoice_parses_structured_output(self):
		client = self._fake_client("end_turn", json.dumps(FULL_EXTRACTION))
		result = extractor.extract_invoice([], [], extractor.Choices(), model=CLAUDE, client=client)

		self.assertEqual(result, FULL_EXTRACTION)
		request = self.requests[0]
		self.assertEqual(request["model"], "claude-opus-5-5")
		self.assertEqual(request["output_config"]["format"]["schema"], extractor.EXTRACTION_SCHEMA)

	def test_refusal_raises(self):
		client = self._fake_client("refusal", "")
		with self.assertRaises(extractor.ExtractionError):
			extractor.extract_invoice([], [], extractor.Choices(), model=CLAUDE, client=client)


class TestIntakeMessagesAndHook(IntegrationTestCase):
	def test_reply_threads_on_last_received_email(self):
		from scout_manager.scout_manager.invoice_intake import messages

		intake = frappe.get_doc(
			{"doctype": DOCTYPE_INVOICE_INTAKE, "sender": "chef@example.com", "subject": "Facture"}
		).insert(ignore_permissions=True)
		received = frappe.get_doc(
			{
				"doctype": "Communication",
				"communication_type": "Communication",
				"communication_medium": "Email",
				"sent_or_received": "Received",
				"subject": "Facture",
				"content": "x",
				"reference_doctype": DOCTYPE_INVOICE_INTAKE,
				"reference_name": intake.name,
			}
		).insert(ignore_permissions=True)

		with patch("frappe.core.doctype.communication.email.make") as make:
			messages._send(intake, SimpleNamespace(email_account=None), "<p>hello</p>")

		kwargs = make.call_args.kwargs
		self.assertEqual(kwargs["recipients"], ["chef@example.com"])
		self.assertEqual(kwargs["in_reply_to"], received.name)
		self.assertTrue(kwargs["subject"].startswith("Re: Facture"))
		self.assertTrue(kwargs["subject"].endswith(f"(#{intake.name})"))
		self.assertTrue(kwargs["send_email"])

	def test_received_email_queues_processing(self):
		doc = SimpleNamespace(
			name="COMM-TEST",
			reference_doctype=DOCTYPE_INVOICE_INTAKE,
			reference_name="FACT-IN-TEST",
			sent_or_received="Received",
			communication_medium="Email",
		)
		with patch.object(processor.frappe, "enqueue") as enqueue:
			processor.on_communication_update(doc)
			doc.sent_or_received = "Sent"
			processor.on_communication_update(doc)

		enqueue.assert_called_once()
		self.assertEqual(enqueue.call_args.kwargs["intake"], "FACT-IN-TEST")
		self.assertTrue(enqueue.call_args.kwargs["deduplicate"])
		self.assertTrue(enqueue.call_args.kwargs["enqueue_after_commit"])
		# One job per email, so a reply is not dropped while an earlier email is being read.
		self.assertIn("COMM-TEST", enqueue.call_args.kwargs["job_id"])


class TestMistralExtractor(IntegrationTestCase):
	def _fake_client(self, finish_reason, content):
		message = SimpleNamespace(content=content)
		response = SimpleNamespace(choices=[SimpleNamespace(finish_reason=finish_reason, message=message)])
		self.requests = []

		def complete(**kwargs):
			self.requests.append(kwargs)
			return response

		return SimpleNamespace(chat=SimpleNamespace(complete=complete))

	def extract(self, client, files=()):
		return extractor.extract_invoice(list(files), [], extractor.Choices(), model=MISTRAL, client=client)

	def test_files_become_document_and_image_urls(self):
		files = [
			extractor.InvoiceFile("a.pdf", "application/pdf", b"%PDF"),
			extractor.InvoiceFile("b.png", "image/png", b"\x89PNG"),
		]
		messages = extractor.build_mistral_messages(files, [], extractor.Choices())

		self.assertEqual(messages[0], {"role": "system", "content": extractor.SYSTEM_PROMPT})
		content = messages[1]["content"]
		self.assertEqual([block["type"] for block in content], ["document_url", "image_url", "text"])
		self.assertEqual(content[0]["document_url"], "data:application/pdf;base64,JVBERg==")
		self.assertTrue(content[1]["image_url"].startswith("data:image/png;base64,"))

	def test_ocr_text_is_sent_as_text(self):
		from scout_manager.scout_manager.invoice_intake import evaluate

		ocr_client = SimpleNamespace(
			ocr=SimpleNamespace(
				process=lambda model, document: SimpleNamespace(
					pages=[SimpleNamespace(markdown=f"{model} {document['type']}")]
				)
			)
		)
		files = evaluate.ocr_files([extractor.InvoiceFile("b.jpg", "image/jpeg", b"\xff\xd8")], "k", ocr_client)
		self.assertEqual((files[0].file_name, files[0].media_type), ("b.jpg.md", "text/markdown"))

		content = extractor.build_mistral_messages(files, [], extractor.Choices())[1]["content"]
		self.assertEqual([block["type"] for block in content], ["text", "text"])
		self.assertIn('<attachment name="b.jpg.md">\nmistral-ocr-latest image_url\n', content[0]["text"])

	def test_request_uses_strict_schema_and_model(self):
		client = self._fake_client("stop", json.dumps(FULL_EXTRACTION))
		self.assertEqual(self.extract(client), FULL_EXTRACTION)

		request = self.requests[0]
		self.assertEqual(request["model"], "mistral-medium-latest")
		json_schema = request["response_format"]["json_schema"]
		self.assertTrue(json_schema["strict"])
		self.assertNotIn("format", json.dumps(json_schema["schema"]))
		self.assertEqual(json_schema["schema"]["required"], extractor.EXTRACTION_SCHEMA["required"])
		self.assertNotIn("reasoning_effort", request)
		self.assertEqual(request["max_tokens"], extractor.MISTRAL_MAX_TOKENS)

	def test_flow_model_extra_params_are_sent(self):
		client = self._fake_client("stop", json.dumps(FULL_EXTRACTION))
		model = extractor.ModelChoice(
			extractor.PROVIDER_MISTRAL,
			"mistral-large-latest",
			params={"reasoning_effort": "none", "max_tokens": 8000},
		)
		extractor.extract_invoice([], [], extractor.Choices(), model=model, client=client)

		self.assertEqual(self.requests[0]["reasoning_effort"], "none")
		self.assertEqual(self.requests[0]["max_tokens"], 8000)

	def test_resolve_model_reads_extra_params(self):
		flow_model = make_flow_model("mistral/mistral-large-latest", "k-mistral")
		frappe.db.set_value("Flow Model", flow_model, "extra_params", '{"reasoning_effort": "none"}')
		frappe.clear_document_cache("Flow Model", flow_model)
		self.assertEqual(extractor.resolve_model(flow_model).params, {"reasoning_effort": "none"})

	def test_text_chunks_are_joined(self):
		text = json.dumps(FULL_EXTRACTION)
		chunks = [
			SimpleNamespace(type="thinking", thinking=[]),
			SimpleNamespace(type="text", text=text[:10]),
			SimpleNamespace(type="text", text=text[10:]),
		]
		self.assertEqual(self.extract(self._fake_client("stop", chunks)), FULL_EXTRACTION)

	def test_truncated_response_raises(self):
		with self.assertRaises(extractor.ExtractionError):
			self.extract(self._fake_client("length", '{"is_invoice": tr'))

	def test_incomplete_json_raises(self):
		with self.assertRaises(extractor.ExtractionError):
			self.extract(self._fake_client("stop", json.dumps({"is_invoice": True})))

	def test_wrong_types_raise(self):
		receipt = FULL_EXTRACTION["receipts"][0]

		def with_receipt(**changes):
			return {**FULL_EXTRACTION, "receipts": [{**receipt, **changes}]}

		with self.assertRaises(extractor.ExtractionError):
			extractor.validate_extraction(with_receipt(items=[{"description": "x", "amount": "4,00"}]))
		with self.assertRaises(extractor.ExtractionError):
			extractor.validate_extraction(with_receipt(grand_total="12,50"))
		with self.assertRaises(extractor.ExtractionError):
			extractor.validate_extraction({**FULL_EXTRACTION, "receipts": [{"grand_total": 1}]})
		with self.assertRaises(extractor.ExtractionError):
			extractor.validate_extraction({**FULL_EXTRACTION, "is_invoice": "yes"})

	def test_settings_reject_model_of_other_provider(self):
		settings = frappe.get_doc(DOCTYPE_INVOICE_INTAKE_SETTINGS)
		settings.enabled = 0
		settings.model = make_flow_model("openai/gpt-5")
		with self.assertRaises(frappe.ValidationError):
			settings.save()


class TestBlindScoring(IntegrationTestCase):
	def test_receipts_pair_by_total_and_count_what_matches(self):
		from scout_manager.scout_manager.invoice_intake import evaluate

		truth = [
			{"store": "A", "date": "2026-11-06", "total": 16.64, "gst": 0.72, "qst": 1.44},
			{"store": "B", "date": "2026-11-06", "total": 15.76, "gst": 0.0, "qst": 0.0},
			{"store": "C", "date": None, "total": 93.67, "gst": 0.38, "qst": 0.0},
		]

		def read(total, gst, qst, date, items):
			return {
				"supplier_name": "x",
				"supplier_tax_id": None,
				"bill_no": None,
				"bill_date": date,
				"currency": "CAD",
				"grand_total": total,
				"gst_amount": gst,
				"qst_amount": qst,
				"items": [{"description": "x", "amount": amount, "taxable": True} for amount in items],
			}

		receipts = [
			read(15.76, 0.72, 1.48, "2026-11-06", [9.99, 4.49]),  # B: total right, taxes invented
			read(16.64, 0.72, 1.44, "2026-11-06", [14.48]),  # A: all right
		]
		counts = evaluate.score_case(truth, receipts, "2026-12-08")

		self.assertEqual(counts["count_ok"], 0)
		self.assertEqual(counts["found"], 2)
		self.assertEqual(counts["total_ok"], 2)
		self.assertEqual(counts["gst_ok"], 1)
		self.assertEqual(counts["qst_ok"], 1)
		self.assertEqual((counts["date_ok"], counts["dates"]), (2, 2))
		self.assertEqual(counts["coherent"], 1)
		self.assertEqual(counts["invoice_total_ok"], 0)

		everything = receipts + [read(93.67, 0.38, None, None, [93.29])]
		counts = evaluate.score_case(truth, everything)
		self.assertEqual((counts["count_ok"], counts["invoice_total_ok"], counts["extra"]), (1, 1, 0))

	def test_truth_refuses_decimal_commas(self):
		import tempfile

		from scout_manager.scout_manager.invoice_intake import evaluate

		with tempfile.NamedTemporaryFile("w", suffix=".csv", delete=False, encoding="utf-8") as stored:
			stored.write("case,store,date,total,gst,qst\nc1,Épicerie,2026-11-06,16.64,0.72,1.44\nc2,X,,\"4,50\",,\n")
		with self.assertRaisesRegex(ValueError, "line 3: total"):
			evaluate.read_truth(stored.name)
