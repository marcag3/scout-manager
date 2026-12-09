"""Turn a completed Scout Invoice Intake into a draft Purchase Invoice."""

from email.utils import parseaddr

import frappe
from erpnext.accounts.party import get_due_date_from_template
from frappe import _
from frappe.utils import cstr, flt, fmt_money

from scout_manager.scout_manager.config.names import DOCTYPE_INVOICE_INTAKE


def find_duplicate(supplier, bill_no, exclude=None, company=None):
	"""Name of a non-cancelled Purchase Invoice with the same supplier invoice number."""
	if not supplier or not bill_no:
		return None
	filters = {"supplier": supplier, "bill_no": bill_no, "docstatus": ["<", 2]}
	if company:
		filters["company"] = company
	if exclude:
		filters["name"] = ["!=", exclude]
	return frappe.db.get_value("Purchase Invoice", filters, "name")


# Cents of rounding between ERPNext's tax lines and the receipt's are normal; more is a misread.
TOTAL_TOLERANCE = 0.05


def required_missing(intake, settings):
	"""Labels of what a Purchase Invoice cannot be created without."""
	missing = []
	if not intake.company:
		missing.append(_("Company"))
	if not intake.supplier:
		missing.append(_("Supplier"))
	if not intake.grand_total or intake.grand_total <= 0:
		missing.append(_("Grand Total"))
	if not intake.cost_center:
		missing.append(_("Cost Center"))
	if not intake.project:
		missing.append(_("Project"))
	if not settings.expense_item:
		missing.append(_("Expense Item (in Scout Invoice Intake Settings)"))
	if settings.taxes_and_charges and not intake.get("items"):
		missing.append(_("Items"))
	return missing


def create_purchase_invoice(intake, settings, ignore_permissions=False):
	"""Create the draft and attach the invoice files. Returns the Purchase Invoice name."""
	missing = required_missing(intake, settings)
	if missing:
		frappe.throw(_("Missing before creating the Purchase Invoice: {0}").format(", ".join(missing)))

	duplicate = find_duplicate(intake.supplier, intake.bill_no, company=intake.company)
	if duplicate:
		frappe.throw(_("Supplier invoice {0} is already recorded in {1}").format(intake.bill_no, duplicate))

	pi = build_purchase_invoice(intake, settings)
	gap = total_gap(pi, intake)
	if gap:
		frappe.throw(
			_(
				"The total computed by ERPNext, {0}, differs from the receipt total {1}: check the items"
			).format(
				fmt_money(pi.grand_total, currency=pi.currency),
				fmt_money(intake.grand_total, currency=pi.currency),
			)
		)
	pi.flags.ignore_permissions = ignore_permissions
	pi.insert()

	for file in intake_files(intake.name):
		frappe.get_doc(
			{
				"doctype": "File",
				"file_url": file.file_url,
				"file_name": file.file_name,
				"attached_to_doctype": "Purchase Invoice",
				"attached_to_name": pi.name,
				"is_private": 1,
			}
		).insert(ignore_permissions=True)

	return pi.name


def build_purchase_invoice(intake, settings):
	"""The draft, not saved, with its totals computed.

	With a tax template in the settings: one line per item before taxes, and ERPNext computes
	GST/QST on the taxable lines (untaxed lines get the 0% Item Tax Template). Without one:
	a single line of the total, taxes included, and no tax lines.
	"""
	description = item_description(intake) or settings.expense_item
	pi = frappe.new_doc("Purchase Invoice")
	pi.update(
		{
			"company": intake.company,
			"supplier": intake.supplier,
			"bill_no": intake.bill_no,
			"bill_date": intake.bill_date,
			"project": intake.project,
			"cost_center": intake.cost_center,
			"remarks": "\n".join(
				[description, _("Received by email from {0} ({1})").format(intake.sender, intake.name)]
			),
		}
	)
	if settings.taxes_and_charges:
		lines = [
			{
				"rate": item.amount,
				"description": item_description(intake, item.description, item.store)
				or settings.expense_item,
				"item_tax_template": None if item.taxable else settings.untaxed_item_tax_template,
			}
			for item in intake.items
		]
	else:
		lines = [{"rate": intake.grand_total, "description": description}]
	for line in lines:
		pi.append(
			"items",
			{
				"item_code": settings.expense_item,
				"qty": 1,
				"project": intake.project,
				"cost_center": intake.cost_center,
				**line,
			},
		)
	pi.set_missing_values()
	if pi.bill_date and pi.payment_terms_template:
		# set_missing_values counts the terms from today, but ERPNext caps the due date at the
		# terms counted from the receipt date: a receipt older than the terms would not save.
		pi.due_date = get_due_date_from_template(pi.payment_terms_template, pi.posting_date, pi.bill_date)
		pi.set("payment_schedule", [])
	pi.set("taxes", [])
	pi.taxes_and_charges = settings.taxes_and_charges or None
	if settings.taxes_and_charges:
		pi.append_taxes_from_master()
		set_tax_dimensions(pi, intake.project, intake.cost_center)
	pi.calculate_taxes_and_totals()
	return pi


def set_tax_dimensions(pi, project, cost_center):
	"""The invoice's unit and project apply to its tax lines too."""
	for tax in pi.taxes:
		tax.cost_center, tax.project = cost_center, project


def total_gap(pi, intake):
	"""How far ERPNext's total is from the receipt's, when more than rounding; else 0."""
	gap = flt(pi.grand_total) - flt(intake.grand_total)
	return gap if abs(gap) > TOTAL_TOLERANCE else 0


def item_description(intake, items=None, store=None):
	"""The store, then what was bought when it was read: « Walmart — Marqueurs ».

	An item read from one of several receipts names its own store.
	"""
	store = store or intake.supplier_name_raw
	return " — ".join(part for part in (store, items or intake.description) if part)


def is_from_intake_sender(communication_sender, intake_sender):
	"""True when an email filed on an intake comes from the address that opened it."""
	address = parseaddr(cstr(communication_sender))[1].strip().lower()
	return bool(address) and address == cstr(intake_sender).strip().lower()


def intake_files(intake_name):
	"""Files received with the intake: on the sender's emails, or attached to the intake by hand.

	Frappe files any email whose subject carries "(#<intake>)" on the intake: attachments from
	another address are left out. Once the leader was asked to send the photos again, the
	photos received after that replace the earlier ones; an answer without photos keeps them.
	"""
	intake_sender, retake_after = frappe.db.get_value(
		DOCTYPE_INVOICE_INTAKE, intake_name, ["sender", "retake_after"]
	)
	communications = [
		row
		for row in frappe.get_all(
			"Communication",
			filters={
				"reference_doctype": DOCTYPE_INVOICE_INTAKE,
				"reference_name": intake_name,
				"sent_or_received": "Received",
			},
			fields=["name", "sender", "creation"],
		)
		if is_from_intake_sender(row.sender, intake_sender)
	]
	fields = ["name", "file_name", "file_url", "file_size", "creation"]
	files = frappe.get_all(
		"File",
		filters={"attached_to_doctype": DOCTYPE_INVOICE_INTAKE, "attached_to_name": intake_name},
		fields=fields,
	)
	sent_on = {row.name: row.creation for row in communications}
	if communications:
		files += frappe.get_all(
			"File",
			filters={"attached_to_doctype": "Communication", "attached_to_name": ["in", list(sent_on)]},
			fields=[*fields, "attached_to_name"],
		)
	asked_after = retake_after and frappe.db.get_value("Communication", retake_after, "creation")
	if asked_after:
		retaken = [file for file in files if (sent_on.get(file.get("attached_to_name")) or file.creation) > asked_after]
		files = retaken or files
	return sorted(files, key=lambda file: file.creation)
