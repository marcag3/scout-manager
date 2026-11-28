"""Who sees Scout Manager on the apps screen."""

import frappe

from scout_manager.scout_manager.config.names import ROLE_SCOUT_TREASURER

APP_ROLES = (ROLE_SCOUT_TREASURER, "Accounts Manager", "System Manager")


def has_app_permission():
	if frappe.session.user == "Administrator":
		return True
	return bool(set(frappe.get_roles()) & set(APP_ROLES))
