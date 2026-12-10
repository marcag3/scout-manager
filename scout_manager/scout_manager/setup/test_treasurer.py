import json
import os
import re
from collections import Counter

import frappe
from frappe.tests import IntegrationTestCase

from scout_manager.scout_manager.config.names import APP_MODULE, WORKSPACE_SCOUT_TREASURER
from scout_manager.scout_manager.setup import treasurer

SIDEBAR_FIXTURE = os.path.join(
	os.path.dirname(__file__), "..", "sidebar", "scout_manager", "scout_manager.json"
)


def _icon_names():
	"""Every icon name the desk can draw, as the sprite sheets declare them."""
	names = set()
	icons_dir = frappe.get_app_path("frappe", "public", "icons")
	for root, _dirs, files in os.walk(icons_dir):
		for file in files:
			if not file.endswith(".svg"):
				continue
			names.add(file[:-4])
			with open(os.path.join(root, file), encoding="utf-8") as svg:
				names.update(
					re.sub(r"^(icon-|es-(line|solid|small)-)", "", icon_id)
					for icon_id in re.findall(r'id="([^"]+)"', svg.read())
				)
	return names


class TestScoutManagerSidebar(IntegrationTestCase):
	def setUp(self):
		with open(SIDEBAR_FIXTURE, encoding="utf-8") as fixture:
			self.fixture = json.load(fixture)

	def test_sidebar_is_named_after_its_module(self):
		# Frappe 16.5 treats the sidebar named after a module as the one that answers for it.
		self.assertEqual(self.fixture["name"], APP_MODULE)
		self.assertEqual(self.fixture["title"], APP_MODULE)
		self.assertEqual(self.fixture["module"], APP_MODULE)
		self.assertEqual(treasurer.SIDEBAR, APP_MODULE)

	def test_sidebar_is_standard_and_owned_by_the_app(self):
		self.assertEqual(self.fixture["doctype"], "Sidebar")
		self.assertEqual(self.fixture["app"], "scout_manager")
		self.assertEqual(self.fixture["standard"], 1)

	def test_sidebar_icons_exist(self):
		known = _icon_names()
		used = {item["icon"] for item in self.fixture["items"] if item.get("icon")}
		used.add(self.fixture["header_icon"])

		self.assertEqual(sorted(used - known), [])

	def test_sidebar_has_no_duplicate_links(self):
		links = Counter(
			(item["link_type"], item.get("link_to") or item.get("url"))
			for item in self.fixture["items"]
			if item["type"] == "Link"
		)

		self.assertEqual([link for link, count in links.items() if count > 1], [])

	def test_top_links_and_sections_each_have_their_own_icon(self):
		# Frappe draws the same "list" icon on every section that sets none.
		icons = [item.get("icon") for item in self.fixture["items"] if not item.get("child")]

		self.assertTrue(all(icons))
		self.assertEqual([icon for icon, count in Counter(icons).items() if count > 1], [])

	def test_sidebar_labels_are_unique(self):
		labels = Counter(item["label"] for item in self.fixture["items"])

		self.assertEqual([label for label, count in labels.items() if count > 1], [])

	def test_exported_sidebar_matches_the_navigation(self):
		fields = ("type", "label", "icon", "link_type", "link_to", "url", "child", "keep_closed")

		def rows(items):
			return [tuple(item.get(field) or None for field in fields) for item in items]

		self.assertEqual(rows(self.fixture["items"]), rows(treasurer._build_sidebar_items()))

	def test_apps_screen_entry_opens_a_desk_page(self):
		(entry,) = frappe.get_hooks("add_to_apps_screen", app_name="scout_manager")

		self.assertEqual(entry["name"], "scout_manager")
		self.assertEqual(entry["route"], "/desk/scout-treasurer")
		self.assertTrue(frappe.get_attr(entry["has_permission"]))


class TestScoutManagerNavigation(IntegrationTestCase):
	def test_dock_opens_the_module_sidebar(self):
		dock_path = os.path.join(os.path.dirname(SIDEBAR_FIXTURE), "..", "..", "..", "dock", "scout_manager")
		with open(os.path.join(dock_path, "scout_manager.json"), encoding="utf-8") as fixture:
			dock = json.load(fixture)

		self.assertEqual(dock["app"], "scout_manager")
		self.assertEqual(dock["standard"], 1)
		self.assertEqual(
			[(row["link_type"], row["link_to"]) for row in dock["items"]], [("Sidebar", APP_MODULE)]
		)
		self.assertTrue(all(row["icon"] and row["title"] for row in dock["items"]))

	def test_app_does_not_ship_the_retired_desktop_icon_grid(self):
		self.assertFalse(os.path.exists(frappe.get_app_path("scout_manager", "desktop_icon")))
		self.assertFalse(os.path.exists(frappe.get_app_path("scout_manager", "workspace_sidebar")))


class TestWorkspaceNavigation(IntegrationTestCase):
	def setUp(self):
		if not frappe.db.exists("Workspace", WORKSPACE_SCOUT_TREASURER):
			self.skipTest("Scout Treasurer workspace is not installed on this site")

	def _links(self):
		return frappe.get_all(
			"Workspace Link",
			filters={"parent": WORKSPACE_SCOUT_TREASURER},
			fields=["idx", "label", "type", "link_type", "link_to", "link_count"],
			order_by="idx asc",
		)

	def test_sync_is_idempotent(self):
		treasurer.sync_workspace_navigation()
		first = self._links()

		treasurer.sync_workspace_navigation()

		self.assertEqual(self._links(), first)

	def test_sync_drops_stray_links(self):
		workspace = frappe.get_doc("Workspace", WORKSPACE_SCOUT_TREASURER)
		workspace.append(
			"links",
			{"type": "Link", "label": "Stray", "link_type": "DocType", "link_to": "Bank Clearance"},
		)
		workspace.save(ignore_permissions=True)

		treasurer.sync_workspace_navigation()

		self.assertNotIn("Stray", [link.label for link in self._links()])

	def test_page_shows_every_shortcut_and_card(self):
		treasurer.sync_workspace_navigation()
		content = json.loads(frappe.db.get_value("Workspace", WORKSPACE_SCOUT_TREASURER, "content"))

		def shown(block_type, key):
			return [block["data"][key] for block in content if block["type"] == block_type]

		self.assertEqual(shown("shortcut", "shortcut_name"), [row["label"] for row in treasurer.SHORTCUTS])
		self.assertEqual(shown("card", "card_name"), [row["label"] for row in treasurer.SECTIONS])

	def test_every_target_exists(self):
		targets = [link[1:] for section in treasurer.SECTIONS for link in section["links"]]
		targets += [(row["type"], row["link_to"]) for row in treasurer.SHORTCUTS if row["type"] != "URL"]

		self.assertEqual([target for target in targets if not frappe.db.exists(*target)], [])


class TestTreasurerPermissions(IntegrationTestCase):
	REFERENCE_DOCTYPES = (
		"Company",
		"Currency",
		"Buying Settings",
		"Accounting Dimension",
		"Party Type",
		"Bank Account Balance",
	)

	@classmethod
	def setUpClass(cls):
		# after_migrate grants the permissions checked here.
		super().setUpClass()
		cls.user = frappe.get_doc(
			{
				"doctype": "User",
				"email": "treasurer-only@example.com",
				"first_name": "Treasurer Only",
				"send_welcome_email": 0,
				"roles": [{"role": treasurer.ROLE}],
			}
		).insert(ignore_permissions=True)

	def test_treasurer_reads_reference_records_without_changing_them(self):
		for doctype in self.REFERENCE_DOCTYPES:
			with self.subTest(doctype=doctype):
				self.assertTrue(frappe.has_permission(doctype, "read", user=self.user.name))
				for action in ("write", "create", "delete"):
					self.assertFalse(frappe.has_permission(doctype, action, user=self.user.name))

	def test_treasurer_opens_every_sidebar_doctype(self):
		# These settings stay with the accounts managers.
		restricted = {"Scout Invoice Intake Settings"}
		linked = {
			item["link_to"]
			for item in treasurer._build_sidebar_items()
			if item.get("link_type") == "DocType" and item["type"] == "Link"
		}

		denied = {name for name in linked if not frappe.has_permission(name, "read", user=self.user.name)}

		self.assertEqual(denied, restricted)
