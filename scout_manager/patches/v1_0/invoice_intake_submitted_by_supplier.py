"""Point Scout Invoice Intake.submitted_by at a Supplier now that Scout Invoice Sender is gone.

The old values are Scout Invoice Sender names (email addresses). Each becomes the one enabled
Supplier that carries the intake's sender address, or is cleared when there is none or several.
"""

import frappe

from scout_manager.scout_manager.config.names import DOCTYPE_INVOICE_INTAKE
from scout_manager.scout_manager.invoice_intake.processor import find_sender_suppliers


def execute():
	for row in frappe.get_all(
		DOCTYPE_INVOICE_INTAKE,
		filters={"submitted_by": ["is", "set"]},
		fields=["name", "sender", "submitted_by"],
	):
		if frappe.db.exists("Supplier", row.submitted_by):
			continue
		suppliers = find_sender_suppliers(row.sender)
		frappe.db.set_value(
			DOCTYPE_INVOICE_INTAKE,
			row.name,
			"submitted_by",
			suppliers[0] if len(suppliers) == 1 else None,
			update_modified=False,
		)
