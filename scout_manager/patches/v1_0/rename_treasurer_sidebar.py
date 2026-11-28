"""Rename the "Scout Treasurer" Sidebar to "Scout Manager" before the app sync.

The app now ships its sidebar under the module name. Without this rename, the sync deletes the
old sidebar as an orphan, and Sidebar.on_trash drops every Dock row that pointed at it, so users
lose their docked entry. A rename keeps those rows (Sidebar.after_rename).
"""

import frappe

from scout_manager.scout_manager.config.names import SIDEBAR_SCOUT_MANAGER, WORKSPACE_SCOUT_TREASURER


def execute():
	old, new = WORKSPACE_SCOUT_TREASURER, SIDEBAR_SCOUT_MANAGER
	if not frappe.db.exists("Sidebar", old) or frappe.db.exists("Sidebar", new):
		return

	frappe.rename_doc("Sidebar", old, new, force=True, show_alert=False)
	# The name comes from the title field. An old modified date lets the shipped JSON overwrite
	# the renamed row during the sync that follows.
	frappe.db.set_value(
		"Sidebar", new, {"title": new, "modified": "2000-01-01 00:00:00"}, update_modified=False
	)
