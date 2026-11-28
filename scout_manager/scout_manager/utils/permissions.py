import frappe
from frappe import _
from frappe.permissions import get_user_permissions

from scout_manager.scout_manager.config.names import ROLE_SCOUT_TREASURER

COTISATION_ROLES = frozenset(
	{
		ROLE_SCOUT_TREASURER,
		"Accounts Manager",
		"System Manager",
	}
)


def require_gl_entry_read():
	frappe.has_permission("GL Entry", "read", throw=True)


def require_company_access(company):
	"""Enforce Company User Permissions, which the raw SQL below would otherwise bypass.

	Only the user's restrictions are checked, not Company doctype access: the Scout
	Treasurer role has no Company permission of its own.
	"""
	allowed = {perm["doc"] for perm in get_user_permissions(frappe.session.user).get("Company", [])}
	if allowed and company not in allowed:
		frappe.throw(
			_("You are not permitted to access company {0}.").format(company), frappe.PermissionError
		)


def require_cotisation_role():
	if set(frappe.get_roles()) & COTISATION_ROLES:
		return

	frappe.throw(_("You are not permitted to create cotisation invoices."), frappe.PermissionError)
