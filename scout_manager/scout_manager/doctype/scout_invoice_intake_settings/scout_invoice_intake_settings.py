import frappe
from frappe import _
from frappe.model.document import Document

from scout_manager.scout_manager.config.names import DOCTYPE_INVOICE_INTAKE


class ScoutInvoiceIntakeSettings(Document):
	# begin: auto-generated types
	# This code is auto-generated. Do not modify anything in this block.

	from typing import TYPE_CHECKING

	if TYPE_CHECKING:
		from frappe.types import DF

		anthropic_api_key: DF.Password | None
		default_company: DF.Link | None
		email_account: DF.Link | None
		enabled: DF.Check
		expense_item: DF.Link | None
		max_file_size_mb: DF.Int
		max_follow_ups: DF.Int
		mistral_api_key: DF.Password | None
		model: DF.Data | None
		provider: DF.Literal["Claude", "Mistral"]
	# end: auto-generated types

	def validate(self):
		self._validate_model()
		if not self.enabled:
			return
		if not self.email_account:
			frappe.throw(_("Set the Email Account before enabling invoice intake"))
		account = frappe.db.get_value(
			"Email Account",
			self.email_account,
			["enable_incoming", "enable_outgoing", "append_to"],
			as_dict=True,
		)
		if not account.enable_incoming or not account.enable_outgoing:
			frappe.throw(
				_("Email Account {0} must have incoming and outgoing enabled").format(self.email_account)
			)
		appends_here = account.append_to == DOCTYPE_INVOICE_INTAKE or frappe.db.exists(
			"IMAP Folder", {"parent": self.email_account, "append_to": DOCTYPE_INVOICE_INTAKE}
		)
		if not appends_here:
			frappe.throw(
				_("Email Account {0} must append to {1}").format(self.email_account, DOCTYPE_INVOICE_INTAKE)
			)
		if self.expense_item and frappe.db.get_value("Item", self.expense_item, "is_stock_item"):
			frappe.throw(_("Expense Item must be a non-stock item"))

	def _validate_model(self):
		model = (self.model or "").strip().lower()
		self.model = model or None
		if not model:
			return
		looks_like = "Claude" if model.startswith("claude") else "Mistral" if "stral" in model else None
		if looks_like and looks_like != self.provider:
			frappe.throw(_("Model {0} is not a {1} model").format(self.model, self.provider))
