import frappe
from frappe import _
from frappe.model.document import Document


class ScoutInvoiceSender(Document):
	# begin: auto-generated types
	# This code is auto-generated. Do not modify anything in this block.

	from typing import TYPE_CHECKING

	if TYPE_CHECKING:
		from frappe.types import DF

		company: DF.Link | None
		default_cost_center: DF.Link | None
		email: DF.Data
		enabled: DF.Check
		full_name: DF.Data
	# end: auto-generated types

	def before_naming(self):
		self.email = (self.email or "").strip().lower()

	def validate(self):
		self.email = (self.email or "").strip().lower()
		if self.default_cost_center and self.company:
			cost_center_company = frappe.db.get_value("Cost Center", self.default_cost_center, "company")
			if cost_center_company != self.company:
				frappe.throw(
					_("Cost Center {0} does not belong to {1}").format(self.default_cost_center, self.company)
				)
