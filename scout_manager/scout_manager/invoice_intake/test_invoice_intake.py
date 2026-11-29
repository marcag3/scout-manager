import base64
import json
from types import SimpleNamespace
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from scout_manager.scout_manager.config.names import (
	DOCTYPE_INVOICE_INTAKE,
	DOCTYPE_INVOICE_INTAKE_SETTINGS,
	DOCTYPE_INVOICE_SENDER,
)
from scout_manager.scout_manager.invoice_intake import extractor, processor
from scout_manager.scout_manager.utils.cost_centers import get_unit_cost_centers

SENDER_EMAIL = "chef.intake@example.com"
SUPPLIER = "_Test Intake Supplier"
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
		self._ensure_supplier()
		self._ensure_item()
		self.sender = self._ensure_sender()
		self._ensure_fiscal_year()

		for field, value in {
			"enabled": 1,
			"expense_item": ITEM,
			"default_company": self.company,
			"max_follow_ups": 2,
			"max_file_size_mb": 10,
			"model": None,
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

	def _ensure_supplier(self):
		if not frappe.db.exists("Supplier", SUPPLIER):
			frappe.get_doc(
				{
					"doctype": "Supplier",
					"supplier_name": SUPPLIER,
					"supplier_group": frappe.get_all("Supplier Group", filters={"is_group": 0}, pluck="name")[
						0
					],
					"tax_id": "123456789RT0001",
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

	def _ensure_sender(self):
		if not frappe.db.exists(DOCTYPE_INVOICE_SENDER, SENDER_EMAIL):
			frappe.get_doc(
				{
					"doctype": DOCTYPE_INVOICE_SENDER,
					"email": SENDER_EMAIL,
					"full_name": "Chef Test",
					"company": self.company,
					"default_cost_center": self.cost_center,
				}
			).insert()
		return frappe.get_doc(DOCTYPE_INVOICE_SENDER, SENDER_EMAIL)

	def make_intake(self, sender=SENDER_EMAIL, attach=True):
		intake = frappe.get_doc(
			{"doctype": DOCTYPE_INVOICE_INTAKE, "sender": sender, "subject": "Facture épicerie camp"}
		).insert(ignore_permissions=True)
		self.receive(intake, "Voici la facture de l'épicerie pour le camp.", attach=attach)
		return intake.name

	def receive(self, intake, text, attach=False, sender=None):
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
		# Make the next communication strictly newer for "latest received" lookups.
		frappe.db.set_value(
			"Communication",
			communication.name,
			"creation",
			frappe.utils.add_to_date(frappe.utils.now_datetime(), seconds=len(self.sent) + 1),
			update_modified=False,
		)
		return communication

	def extraction(self, **overrides):
		result = {
			"is_invoice": True,
			"supplier_name": SUPPLIER,
			"supplier_tax_id": "123456789RT0001",
			"supplier": SUPPLIER,
			"bill_no": f"T-{frappe.generate_hash(length=8)}",
			"bill_date": "2026-11-20",
			"currency": "CAD",
			"grand_total": 114.98,
			"gst_amount": 5.0,
			"qst_amount": 9.98,
			"description": "Épicerie pour le camp",
			"project": self.project,
			"project_to_create": None,
			"cost_center": self.cost_center,
			"notes": "",
		}
		result.update(overrides)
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
		self.assertTrue(
			frappe.db.exists("File", {"attached_to_doctype": "Purchase Invoice", "attached_to_name": pi.name})
		)
		self.assertEqual(intake.gst_amount, 5.0)
		self.assertEqual(intake.qst_amount, 9.98)
		self.assertEqual(len(self.sent), 1)
		self.assertIn("approbation", self.sent[0])
		self.assertEqual(fake.calls[0].files[0].media_type, "application/pdf")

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
		intake.supplier = SUPPLIER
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

	def test_cost_center_defaults_to_sender_unit(self):
		fake = FakeExtractor(self.extraction(cost_center=None))
		intake = self.process(self.make_intake(), fake)

		self.assertEqual(intake.cost_center, self.sender.default_cost_center)

	def test_unknown_supplier_goes_to_treasurer(self):
		fake = FakeExtractor(
			self.extraction(supplier=None, supplier_name="Quincaillerie Inconnue", supplier_tax_id="999")
		)
		intake = self.process(self.make_intake(), fake)

		self.assertEqual(intake.status, "Needs Review")
		self.assertIn("Quincaillerie Inconnue", intake.review_reason)
		self.assertIsNone(intake.purchase_invoice)
		self.assertEqual(len(self.alerts), 1)
		self.assertEqual(self.sent, [])

	def test_invented_picks_are_dropped(self):
		fake = FakeExtractor(self.extraction(supplier="Not A Supplier", project="PROJ-DOES-NOT-EXIST"))
		intake = self.process(self.make_intake(), fake)

		self.assertIsNone(intake.supplier)
		self.assertIsNone(intake.project)
		self.assertEqual(intake.status, "Awaiting Info")

	def test_duplicate_supplier_invoice_goes_to_treasurer(self):
		first = self.extraction()
		self.process(self.make_intake(), FakeExtractor(first))

		intake = self.process(self.make_intake(), FakeExtractor(self.extraction(bill_no=first["bill_no"])))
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

	def test_thread_text_keeps_line_breaks(self):
		self.assertEqual(
			processor.html_to_text("Choisis :<br>1. Camp 2026<br/>2. Souper &amp; danse"),
			"Choisis :\n1. Camp 2026\n2. Souper & danse",
		)

	def test_treasurer_creates_invoice_after_setting_supplier(self):
		fake = FakeExtractor(self.extraction(supplier=None, supplier_name="Nouveau Fournisseur"))
		intake = self.process(self.make_intake(), fake)
		self.assertEqual(intake.status, "Needs Review")

		intake.supplier = SUPPLIER
		intake.save()
		pi_name = intake.create_purchase_invoice()

		self.assertEqual(frappe.db.get_value("Purchase Invoice", pi_name, "supplier"), SUPPLIER)
		self.assertEqual(frappe.db.get_value(DOCTYPE_INVOICE_INTAKE, intake.name, "status"), "Created")


FULL_EXTRACTION = {
	"is_invoice": True,
	"supplier_name": "Épicerie",
	"supplier_tax_id": None,
	"supplier": None,
	"bill_no": "42",
	"bill_date": "2026-11-20",
	"currency": "CAD",
	"grand_total": 12.5,
	"gst_amount": None,
	"qst_amount": None,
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
		schema = extractor.EXTRACTION_SCHEMA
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

	def test_request_uses_strict_schema_and_model(self):
		client = self._fake_client("stop", json.dumps(FULL_EXTRACTION))
		self.assertEqual(self.extract(client), FULL_EXTRACTION)

		request = self.requests[0]
		self.assertEqual(request["model"], "mistral-medium-latest")
		json_schema = request["response_format"]["json_schema"]
		self.assertTrue(json_schema["strict"])
		self.assertNotIn("format", json.dumps(json_schema["schema"]))
		self.assertEqual(json_schema["schema"]["required"], extractor.EXTRACTION_SCHEMA["required"])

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
		with self.assertRaises(extractor.ExtractionError):
			extractor.validate_extraction({**FULL_EXTRACTION, "grand_total": "12,50"})
		with self.assertRaises(extractor.ExtractionError):
			extractor.validate_extraction({**FULL_EXTRACTION, "is_invoice": "yes"})

	def test_settings_reject_model_of_other_provider(self):
		settings = frappe.get_doc(DOCTYPE_INVOICE_INTAKE_SETTINGS)
		settings.enabled = 0
		settings.model = make_flow_model("openai/gpt-5")
		with self.assertRaises(frappe.ValidationError):
			settings.save()
