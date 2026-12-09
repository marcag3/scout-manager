import frappe
from frappe import _
from frappe.model.document import Document


class ScoutInvoiceIntake(Document):
	# begin: auto-generated types
	# This code is auto-generated. Do not modify anything in this block.

	from typing import TYPE_CHECKING

	if TYPE_CHECKING:
		from frappe.types import DF

		from scout_manager.scout_manager.doctype.scout_invoice_intake_item.scout_invoice_intake_item import (
			ScoutInvoiceIntakeItem,
		)

		bill_date: DF.Date | None
		bill_no: DF.Data | None
		company: DF.Link | None
		cost_center: DF.Link | None
		currency: DF.Link | None
		description: DF.SmallText | None
		error: DF.SmallText | None
		extracted_json: DF.Code | None
		follow_up_count: DF.Int
		grand_total: DF.Currency
		gst_amount: DF.Currency
		items: DF.Table[ScoutInvoiceIntakeItem]
		last_processed_communication: DF.Link | None
		missing_fields: DF.SmallText | None
		original_sender: DF.Data | None
		photos_before_retake: DF.Int
		project: DF.Link | None
		project_to_create: DF.Data | None
		purchase_invoice: DF.Link | None
		qst_amount: DF.Currency
		retake_after: DF.Link | None
		review_reason: DF.SmallText | None
		sender: DF.Data | None
		status: DF.Literal["Received", "Awaiting Info", "Needs Review", "Created", "Rejected", "Error"]
		subject: DF.Data | None
		submitted_by: DF.Link | None
		supplier: DF.Link | None
		supplier_name_raw: DF.Data | None
		supplier_tax_id_raw: DF.Data | None
	# end: auto-generated types

	def validate(self):
		if self.sender:
			self.sender = self.sender.strip().lower()
		if self.project:
			self.project_to_create = None

	@frappe.whitelist()
	def create_purchase_invoice(self):
		"""Treasurer action once the supplier and context are set by hand."""
		from scout_manager.scout_manager.invoice_intake.processor import get_settings
		from scout_manager.scout_manager.invoice_intake.purchase_invoice import create_purchase_invoice

		self.check_permission("write")
		frappe.has_permission("Purchase Invoice", "create", throw=True)
		# Lock the row: a background run may be reading the same intake right now.
		locked = frappe.db.get_value(
			self.doctype, self.name, ["purchase_invoice", "status"], as_dict=True, for_update=True
		)
		if locked.purchase_invoice:
			frappe.throw(_("Purchase Invoice {0} already exists").format(locked.purchase_invoice))
		if locked.status == "Rejected":
			frappe.throw(
				_(
					"This email came from an unknown address. Add it to the leader's Supplier contact, then click Read Again."
				)
			)

		self.purchase_invoice = create_purchase_invoice(self, get_settings())
		self.status = "Created"
		self.review_reason = None
		self.save()
		return self.purchase_invoice

	@frappe.whitelist()
	def reprocess(self):
		"""Read the invoice and the thread again in the background."""
		self.check_permission("write")
		if self.purchase_invoice:
			frappe.throw(_("Purchase Invoice {0} already exists").format(self.purchase_invoice))
		from scout_manager.scout_manager.invoice_intake.processor import enqueue_processing

		enqueue_processing(self.name, job_key="reprocess", force=True)
