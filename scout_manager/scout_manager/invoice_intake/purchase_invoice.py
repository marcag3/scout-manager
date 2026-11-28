"""Turn a completed Scout Invoice Intake into a draft Purchase Invoice."""

from email.utils import parseaddr

import frappe
from frappe import _
from frappe.utils import cstr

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
	return missing


def create_purchase_invoice(intake, settings, ignore_permissions=False):
	"""Create the draft and attach the invoice files. Returns the Purchase Invoice name."""
	missing = required_missing(intake, settings)
	if missing:
		frappe.throw(_("Missing before creating the Purchase Invoice: {0}").format(", ".join(missing)))

	duplicate = find_duplicate(intake.supplier, intake.bill_no, company=intake.company)
	if duplicate:
		frappe.throw(_("Supplier invoice {0} is already recorded in {1}").format(intake.bill_no, duplicate))

	project = intake.project
	pi = frappe.new_doc("Purchase Invoice")
	pi.update(
		{
			"company": intake.company,
			"supplier": intake.supplier,
			"bill_no": intake.bill_no,
			"bill_date": intake.bill_date,
			"project": project,
			"cost_center": intake.cost_center,
			"remarks": _("Received by email from {0} ({1})").format(intake.sender, intake.name),
		}
	)
	pi.append(
		"items",
		{
			"item_code": settings.expense_item,
			"qty": 1,
			"rate": intake.grand_total,
			"description": intake.description or settings.expense_item,
			"project": project,
			"cost_center": intake.cost_center,
		},
	)
	pi.set_missing_values()
	# The total is taxes included and goes to expense: no tax lines for now.
	pi.taxes_and_charges = None
	pi.set("taxes", [])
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


def is_from_intake_sender(communication_sender, intake_sender):
	"""True when an email filed on an intake comes from the address that opened it."""
	address = parseaddr(cstr(communication_sender))[1].strip().lower()
	return bool(address) and address == cstr(intake_sender).strip().lower()


def intake_files(intake_name):
	"""Files received with the intake: on the sender's emails, or attached to the intake by hand.

	Frappe files any email whose subject carries "(#<intake>)" on the intake: attachments from
	another address are left out.
	"""
	intake_sender = frappe.db.get_value(DOCTYPE_INVOICE_INTAKE, intake_name, "sender")
	communications = [
		row.name
		for row in frappe.get_all(
			"Communication",
			filters={
				"reference_doctype": DOCTYPE_INVOICE_INTAKE,
				"reference_name": intake_name,
				"sent_or_received": "Received",
			},
			fields=["name", "sender"],
		)
		if is_from_intake_sender(row.sender, intake_sender)
	]
	files = frappe.get_all(
		"File",
		filters={"attached_to_doctype": DOCTYPE_INVOICE_INTAKE, "attached_to_name": intake_name},
		fields=["name", "file_name", "file_url", "file_size", "creation"],
	)
	if communications:
		files += frappe.get_all(
			"File",
			filters={"attached_to_doctype": "Communication", "attached_to_name": ["in", communications]},
			fields=["name", "file_name", "file_url", "file_size", "creation"],
		)
	return sorted(files, key=lambda file: file.creation)
