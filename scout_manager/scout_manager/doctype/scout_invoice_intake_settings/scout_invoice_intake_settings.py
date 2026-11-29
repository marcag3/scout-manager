import frappe
from frappe import _
from frappe.model.document import Document

from scout_manager.scout_manager.config.names import DOCTYPE_INVOICE_INTAKE
from scout_manager.scout_manager.invoice_intake.extractor import PROVIDERS, model_provider


class ScoutInvoiceIntakeSettings(Document):
	# begin: auto-generated types
	# This code is auto-generated. Do not modify anything in this block.

	from typing import TYPE_CHECKING

	if TYPE_CHECKING:
		from frappe.types import DF

		default_company: DF.Link | None
		email_account: DF.Link | None
		enabled: DF.Check
		expense_item: DF.Link | None
		forwarding_addresses: DF.SmallText | None
		max_file_size_mb: DF.Int
		max_follow_ups: DF.Int
		model: DF.Link | None
		taxes_and_charges: DF.Link | None
		untaxed_item_tax_template: DF.Link | None
	# end: auto-generated types

	def validate(self):
		self._validate_model()
		self._validate_taxes()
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

	def _validate_taxes(self):
		"""The untaxed template must zero every account the purchase template charges."""
		if not self.taxes_and_charges:
			return
		if not self.untaxed_item_tax_template:
			frappe.throw(_("Set the Item Tax Template for untaxed lines with the tax template"))
		heads = frappe.get_all(
			"Purchase Taxes and Charges",
			filters={"parenttype": "Purchase Taxes and Charges Template", "parent": self.taxes_and_charges},
			pluck="account_head",
		)
		accounts = set(heads)
		if len(accounts) < len(heads):
			# ERPNext keys an item's tax rates by account: two taxes on one account get one rate.
			frappe.throw(
				_(
					"Tax template {0} must use a different account for each tax (one for GST, one for QST)"
				).format(self.taxes_and_charges)
			)
		zeroed = set(
			frappe.get_all(
				"Item Tax Template Detail",
				filters={
					"parenttype": "Item Tax Template",
					"parent": self.untaxed_item_tax_template,
					"tax_rate": 0,
				},
				pluck="tax_type",
			)
		)
		if accounts - zeroed:
			frappe.throw(
				_("Item Tax Template {0} must set these accounts to 0%: {1}").format(
					self.untaxed_item_tax_template, ", ".join(sorted(accounts - zeroed))
				)
			)

	def _validate_model(self):
		if self.model and model_provider(self.model) not in PROVIDERS:
			frappe.throw(_("Model {0} is not an Anthropic or Mistral model").format(self.model))
