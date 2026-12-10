import json

import frappe

from scout_manager.scout_manager.config.names import (
	ARGENT_DISPONIBLE_BLOCK,
	ARGENT_DISPONIBLE_BLOCK_LABEL,
	RENAMED_LINK_TARGETS,
	REPORT_ARGENT_DISPONIBLE,
	REPORT_BALANCE_SHEET_CC,
	REPORT_RENTABILITE_CC,
	ROLE_SCOUT_TREASURER,
	SIDEBAR_SCOUT_MANAGER,
	WORKSPACE_SCOUT_TREASURER,
)

ROLE = ROLE_SCOUT_TREASURER
WORKSPACE = WORKSPACE_SCOUT_TREASURER
SIDEBAR = SIDEBAR_SCOUT_MANAGER
DASHBOARD = WORKSPACE_SCOUT_TREASURER

# DocType -> permission level for the Scout Treasurer role.
# Transactional docs need submit; setup masters need write; audit views are read-only.
DOCTYPE_PERMISSIONS = {
	"Scout Invoice Intake": {
		"read": 1,
		"write": 1,
		"create": 1,
		"export": 1,
		"print": 1,
		"email": 1,
		"report": 1,
	},
	"Customer": {"read": 1, "write": 1, "create": 1, "export": 1, "print": 1, "email": 1, "report": 1},
	"Contact": {"read": 1, "write": 1, "create": 1, "export": 1, "print": 1, "email": 1, "report": 1},
	"Address": {"read": 1, "write": 1, "create": 1, "export": 1, "print": 1, "email": 1, "report": 1},
	"Supplier": {"read": 1, "write": 1, "create": 1, "export": 1, "print": 1, "email": 1, "report": 1},
	"Sales Invoice": {
		"read": 1,
		"write": 1,
		"create": 1,
		"submit": 1,
		"cancel": 1,
		"export": 1,
		"print": 1,
		"email": 1,
		"report": 1,
	},
	"Item": {"read": 1, "write": 1, "create": 1, "export": 1, "print": 1, "email": 1, "report": 1},
	"Dunning": {
		"read": 1,
		"write": 1,
		"create": 1,
		"submit": 1,
		"cancel": 1,
		"export": 1,
		"print": 1,
		"email": 1,
	},
	"Process Statement Of Accounts": {
		"read": 1,
		"write": 1,
		"create": 1,
		"submit": 1,
		"cancel": 1,
		"export": 1,
		"print": 1,
		"email": 1,
	},
	"Purchase Invoice": {
		"read": 1,
		"write": 1,
		"create": 1,
		"submit": 1,
		"cancel": 1,
		"export": 1,
		"print": 1,
		"email": 1,
		"report": 1,
	},
	"Payment Entry": {
		"read": 1,
		"write": 1,
		"create": 1,
		"submit": 1,
		"cancel": 1,
		"export": 1,
		"print": 1,
		"email": 1,
		"report": 1,
	},
	"Payment Reconciliation": {"read": 1, "write": 1, "create": 1, "submit": 1, "cancel": 1},
	"Unreconcile Payment": {"read": 1, "write": 1, "create": 1, "submit": 1, "cancel": 1},
	"Bank Statement Import": {"read": 1, "write": 1, "create": 1, "submit": 1, "cancel": 1},
	"Scout Bank Import": {"read": 1, "write": 1, "create": 1, "delete": 1},
	"Bank Import Config": {"read": 1},
	"Bank Reconciliation Tool": {"read": 1, "write": 1},
	"Bank Clearance": {"read": 1, "write": 1, "create": 1, "submit": 1, "cancel": 1},
	"Process Payment Reconciliation": {"read": 1, "write": 1, "create": 1, "submit": 1, "cancel": 1},
	"Bank Transaction Rule": {"read": 1, "write": 1, "create": 1, "delete": 1},
	"Bank Transaction": {
		"read": 1,
		"write": 1,
		"create": 1,
		"submit": 1,
		"cancel": 1,
		"export": 1,
		"report": 1,
	},
	"Journal Entry": {
		"read": 1,
		"write": 1,
		"create": 1,
		"submit": 1,
		"cancel": 1,
		"export": 1,
		"print": 1,
		"email": 1,
		"report": 1,
	},
	"Period Closing Voucher": {"read": 1, "write": 1, "create": 1, "submit": 1, "cancel": 1},
	"Cost Center": {"read": 1, "write": 1, "create": 1, "export": 1, "report": 1},
	"Project": {"read": 1, "write": 1, "create": 1, "export": 1, "report": 1},
	"Budget": {"read": 1, "write": 1, "create": 1, "submit": 1, "cancel": 1, "export": 1, "report": 1},
	"Account": {"read": 1, "write": 1, "create": 1, "export": 1, "report": 1},
	"Bank": {"read": 1, "write": 1, "create": 1},
	"Bank Account": {"read": 1, "write": 1, "create": 1, "export": 1, "report": 1},
	"Fiscal Year": {"read": 1, "write": 1, "create": 1},
	"Accounts Settings": {"read": 1, "write": 1},
	"GL Entry": {"read": 1, "export": 1, "report": 1},
	# Reference records that ERPNext's forms, reports and banking page read on the user's behalf.
	"Company": {"read": 1},
	"Currency": {"read": 1},
	"Buying Settings": {"read": 1},
	"Accounting Dimension": {"read": 1},
	"Party Type": {"read": 1},
	"Bank Account Balance": {"read": 1},
	"Dashboard": {"read": 1},
	"Dashboard Chart": {"read": 1},
	"Number Card": {"read": 1},
	"Workspace": {"read": 1},
}

REPORTS = [
	"Accounts Receivable",
	"Customer Credit Balance",
	"Customer Ledger Summary",
	"Accounts Payable",
	"Supplier Ledger Summary",
	"Budget Variance Report",
	"Trial Balance",
	"Profit and Loss Statement",
	"Balance Sheet",
	REPORT_BALANCE_SHEET_CC,
	"Cash Flow",
	"General Ledger",
	REPORT_RENTABILITE_CC,
	REPORT_ARGENT_DISPONIBLE,
	"Bank Reconciliation Statement",
]

# The treasurer's navigation. The workspace page and the sidebar are both built from it on each
# migrate, so edit it here rather than in their JSON files.
#
# Rules for a label: short enough not to be cut in the sidebar (in French too), and specific to the
# app when its French differs from ERPNext's, because a translation applies to the whole site.
# An icon must exist in Frappe's icon sets (public/icons): an unknown name renders blank. Only
# shortcuts and sections draw one; a section without any falls back to the same "list" icon.
SHORTCUTS = [
	{
		"label": "Dashboard",
		"type": "Dashboard",
		"link_to": DASHBOARD,
		"icon": "layout-dashboard",
		"color": "Blue",
	},
	{
		"label": "Email Invoices",
		"type": "DocType",
		"link_to": "Scout Invoice Intake",
		"icon": "inbox",
		"color": "Orange",
	},
	{
		"label": "Import Statement",
		"type": "DocType",
		"link_to": "Scout Bank Import",
		"icon": "upload",
		"color": "Grey",
	},
	{"label": "Reconcile Bank", "type": "URL", "url": "/banking", "icon": "landmark", "color": "Green"},
]

# Each link is (label, link type, target).
SECTIONS = [
	{
		"label": "Troop Income",
		"icon": "hand-coins",
		"links": [
			("Customer Invoices", "DocType", "Sales Invoice"),
			("Customers", "DocType", "Customer"),
			("Contacts", "DocType", "Contact"),
			("Reminders", "DocType", "Dunning"),
			("Account Statements", "DocType", "Process Statement Of Accounts"),
			("Amounts Receivable", "Report", "Accounts Receivable"),
		],
	},
	{
		"label": "Troop Expenses",
		"icon": "shopping-cart",
		"links": [
			("Supplier Invoices", "DocType", "Purchase Invoice"),
			("Suppliers", "DocType", "Supplier"),
			("Amounts Payable", "Report", "Accounts Payable"),
		],
	},
	{
		"label": "Treasury",
		"icon": "banknote",
		"links": [
			("Payments", "DocType", "Payment Entry"),
			("Bank Transactions", "DocType", "Bank Transaction"),
			("Match Payments", "DocType", "Payment Reconciliation"),
			("Reconciliation Report", "Report", "Bank Reconciliation Statement"),
		],
	},
	{
		"label": "Units & Projects",
		"icon": "tent",
		"keep_closed": 1,
		"links": [
			("Available Funds", "Report", REPORT_ARGENT_DISPONIBLE),
			("Project Profitability", "Report", REPORT_RENTABILITE_CC),
			("Projects", "DocType", "Project"),
			("Units", "DocType", "Cost Center"),
			("Budgets", "DocType", "Budget"),
			("Budget Variance", "Report", "Budget Variance Report"),
		],
	},
	{
		"label": "Financial Reports",
		"icon": "chart-column",
		"keep_closed": 1,
		"links": [
			("Profit and Loss", "Report", "Profit and Loss Statement"),
			("Balance Sheet", "Report", "Balance Sheet"),
			("Balance Sheet by Unit", "Report", REPORT_BALANCE_SHEET_CC),
			("Cash Flow", "Report", "Cash Flow"),
			("Trial Balance", "Report", "Trial Balance"),
			("General Ledger", "Report", "General Ledger"),
			("Credit Balances", "Report", "Customer Credit Balance"),
			("Customer Summary", "Report", "Customer Ledger Summary"),
			("Supplier Summary", "Report", "Supplier Ledger Summary"),
		],
	},
	{
		"label": "Journal & Closing",
		"icon": "book",
		"keep_closed": 1,
		"links": [
			("Journal Entries", "DocType", "Journal Entry"),
			("Undo Matching", "DocType", "Unreconcile Payment"),
			("Period Closing", "DocType", "Period Closing Voucher"),
		],
	},
	{
		"label": "Setup",
		"icon": "settings",
		"keep_closed": 1,
		"links": [
			("Chart of Accounts", "DocType", "Account"),
			("Banks", "DocType", "Bank"),
			("Bank Accounts", "DocType", "Bank Account"),
			("Fiscal Years", "DocType", "Fiscal Year"),
			("Items", "DocType", "Item"),
			("Accounting Settings", "DocType", "Accounts Settings"),
			("Bank Import Settings", "DocType", "Bank Import Config"),
			("Email Invoice Settings", "DocType", "Scout Invoice Intake Settings"),
		],
	},
]


def setup_scout_treasurer():
	refresh_renamed_workspace_links()
	ensure_role()
	ensure_doctype_permissions()
	ensure_report_permissions()
	sync_workspace_navigation()
	sync_scout_treasurer_sidebar()
	set_default_workspace_for_role()


def refresh_renamed_workspace_links():
	"""Point workspace links at renamed English report and widget records."""
	if not frappe.db.exists("Workspace", WORKSPACE):
		return

	workspace = frappe.get_doc("Workspace", WORKSPACE)
	changed = False

	for link in workspace.links:
		new_target = RENAMED_LINK_TARGETS.get(link.link_to)
		if new_target:
			link.link_to = new_target
			changed = True
		if link.label in RENAMED_LINK_TARGETS:
			link.label = RENAMED_LINK_TARGETS[link.label]
			changed = True

	for shortcut in workspace.shortcuts:
		new_target = RENAMED_LINK_TARGETS.get(shortcut.link_to)
		if new_target:
			shortcut.link_to = new_target
			changed = True
		if shortcut.label in RENAMED_LINK_TARGETS:
			shortcut.label = RENAMED_LINK_TARGETS[shortcut.label]
			changed = True

	for block in workspace.custom_blocks:
		new_target = RENAMED_LINK_TARGETS.get(block.custom_block_name)
		if new_target:
			block.custom_block_name = new_target
			if new_target == ARGENT_DISPONIBLE_BLOCK:
				block.label = ARGENT_DISPONIBLE_BLOCK_LABEL
			else:
				block.label = new_target
			changed = True
		elif (
			block.custom_block_name == ARGENT_DISPONIBLE_BLOCK
			and block.label != ARGENT_DISPONIBLE_BLOCK_LABEL
		):
			block.label = ARGENT_DISPONIBLE_BLOCK_LABEL
			changed = True

	content = json.loads(workspace.content or "[]")
	for block in content:
		if block.get("type") != "custom_block":
			continue

		block_name = block.get("data", {}).get("custom_block_name")
		if block_name in {ARGENT_DISPONIBLE_BLOCK, ARGENT_DISPONIBLE_BLOCK_LABEL, "Argent disponible"}:
			if block_name != ARGENT_DISPONIBLE_BLOCK_LABEL:
				block["data"]["custom_block_name"] = ARGENT_DISPONIBLE_BLOCK_LABEL
				changed = True

	for old_name, new_name in RENAMED_LINK_TARGETS.items():
		if old_name == ARGENT_DISPONIBLE_BLOCK_LABEL:
			continue

		updated_content = json.dumps(content)
		if old_name in updated_content:
			content = json.loads(updated_content.replace(old_name, new_name))
			changed = True

	if changed:
		workspace.content = json.dumps(content)

	if not changed:
		return

	workspace.flags.ignore_links = True
	workspace.save(ignore_permissions=True)


def ensure_role():
	if frappe.db.exists("Role", ROLE):
		return

	frappe.get_doc(
		{
			"doctype": "Role",
			"role_name": ROLE,
			"desk_access": 1,
			"is_custom": 1,
		}
	).insert(ignore_permissions=True)


def ensure_doctype_permissions():
	from frappe.permissions import add_permission, update_permission_property

	for doctype, permissions in DOCTYPE_PERMISSIONS.items():
		if not frappe.db.exists("DocType", doctype):
			continue

		if not frappe.db.exists("Custom DocPerm", {"parent": doctype, "role": ROLE}):
			add_permission(doctype, ROLE, 0)

		for perm_type, value in permissions.items():
			if value:
				update_permission_property(doctype, ROLE, 0, perm_type, 1)


def ensure_report_permissions():
	# Append roles via the Report doc: direct Has Role inserts hit Frappe's
	# before_insert, which matches parent+role without parenttype and can
	# false-positive when a Dashboard Chart shares the report name.
	for report in REPORTS:
		if not frappe.db.exists("Report", report):
			continue

		doc = frappe.get_doc("Report", report)
		if any(row.role == ROLE for row in doc.roles):
			continue

		doc.append("roles", {"role": ROLE})
		doc.save(ignore_permissions=True)


def sync_workspace_navigation():
	"""Rebuild the workspace's shortcuts and cards from SHORTCUTS and SECTIONS."""
	if not frappe.db.exists("Workspace", WORKSPACE):
		return

	workspace = frappe.get_doc("Workspace", WORKSPACE)

	workspace.shortcuts = []
	for shortcut in SHORTCUTS:
		workspace.append("shortcuts", {key: value for key, value in shortcut.items() if key != "icon"})

	workspace.links = []
	for section in SECTIONS:
		workspace.append(
			"links",
			{
				"type": "Card Break",
				"label": section["label"],
				"link_type": "DocType",
				# Workspace.build_links_table_from_card deletes by this count on a card edit in the UI.
				"link_count": len(section["links"]),
			},
		)
		for label, link_type, link_to in section["links"]:
			workspace.append(
				"links",
				{
					"type": "Link",
					"label": label,
					"link_type": link_type,
					"link_to": link_to,
					"is_query_report": 1 if link_type == "Report" else 0,
				},
			)

	workspace.content = json.dumps(_build_workspace_content())
	workspace.flags.ignore_links = True
	workspace.save(ignore_permissions=True)


def _build_workspace_content():
	def block(block_id, block_type, **data):
		return {"id": block_id, "type": block_type, "data": data}

	return [
		block("funds", "custom_block", custom_block_name=ARGENT_DISPONIBLE_BLOCK_LABEL, col=12),
		block("funds-spacer", "spacer", col=12),
		*(
			block(f"shortcut-{i}", "shortcut", shortcut_name=shortcut["label"], col=3)
			for i, shortcut in enumerate(SHORTCUTS, 1)
		),
		block("shortcuts-spacer", "spacer", col=12),
		*(
			block(f"card-{i}", "card", card_name=section["label"], col=4)
			for i, section in enumerate(SECTIONS, 1)
		),
	]


def sync_scout_treasurer_sidebar():
	if not frappe.db.exists("Sidebar", SIDEBAR):
		return

	sidebar = frappe.get_doc("Sidebar", SIDEBAR)
	sidebar.items = []
	for item in _build_sidebar_items():
		sidebar.append("items", item)
	sidebar.flags.ignore_links = True
	# Sidebar.on_update writes the standard fixture to scout_manager/sidebar in developer mode.
	sidebar.save(ignore_permissions=True)


def _build_sidebar_items():
	items = [
		{"type": "Link", "label": "Home", "icon": "home", "link_type": "Workspace", "link_to": WORKSPACE}
	]

	for shortcut in SHORTCUTS:
		item = {"type": "Link", "label": shortcut["label"], "icon": shortcut["icon"]}
		if shortcut["type"] == "URL":
			item.update(link_type="URL", url=shortcut["url"])
		else:
			item.update(link_type=shortcut["type"], link_to=shortcut["link_to"])
		items.append(item)

	for section in SECTIONS:
		items.append(
			{
				"type": "Section Break",
				"label": section["label"],
				"icon": section["icon"],
				"link_type": "DocType",
				"collapsible": 1,
				"indent": 1,
				"keep_closed": section.get("keep_closed", 0),
			}
		)
		for label, link_type, link_to in section["links"]:
			items.append(
				{"type": "Link", "label": label, "link_type": link_type, "link_to": link_to, "child": 1}
			)

	return items


def set_default_workspace_for_role():
	"""Set Scout Treasurer as the default workspace for users who only have treasurer-facing roles."""
	if not frappe.db.exists("Workspace", WORKSPACE):
		return

	treasurer_users = frappe.get_all(
		"Has Role",
		filters={"role": ROLE, "parenttype": "User"},
		pluck="parent",
	)
	admin_roles = {"Administrator", "System Manager", "Accounts Manager", "Accounts User"}

	for user in treasurer_users:
		if user in ("Administrator", "Guest"):
			continue

		user_roles = set(frappe.get_roles(user)) - {"All", "Guest"}
		if user_roles & admin_roles:
			continue

		frappe.db.set_value("User", user, "default_workspace", WORKSPACE, update_modified=False)
