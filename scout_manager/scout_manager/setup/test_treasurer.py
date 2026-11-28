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
		used |= {icon for icon in treasurer.DOCTYPE_ICONS.values()}
		used |= set(treasurer.SHORTCUT_ICONS.values())
		used.add(self.fixture["header_icon"])

		self.assertEqual(sorted(used - known), [])

	def test_sidebar_has_no_duplicate_links(self):
		links = Counter(
			(item["link_type"], item.get("link_to") or item.get("url"))
			for item in self.fixture["items"]
			if item["type"] == "Link"
		)

		self.assertEqual([link for link, count in links.items() if count > 1], [])

	def test_bank_import_config_sits_in_the_banking_section(self):
		section = None
		sections = {}
		for item in self.fixture["items"]:
			if item["type"] == "Section Break":
				section = item["label"]
			elif item["type"] == "Link" and section:
				sections.setdefault(section, []).append(item["label"])

		self.assertIn("Bank Import Config", sections["Banking"])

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


class TestBankingWorkspaceLinks(IntegrationTestCase):
	def setUp(self):
		if not frappe.db.exists("Workspace", WORKSPACE_SCOUT_TREASURER):
			self.skipTest("Scout Treasurer workspace is not installed on this site")

	def _links(self):
		return frappe.get_all(
			"Workspace Link",
			filters={"parent": WORKSPACE_SCOUT_TREASURER},
			fields=["idx", "label", "type"],
			order_by="idx asc",
		)

	def test_ensure_banking_links_is_idempotent(self):
		treasurer.ensure_banking_workspace_links()
		first = self._links()

		treasurer.ensure_banking_workspace_links()
		treasurer.ensure_banking_workspace_links()

		self.assertEqual(self._links(), first)

	def test_ensure_banking_links_recovers_from_duplicates(self):
		treasurer.ensure_banking_workspace_links()
		workspace = frappe.get_doc("Workspace", WORKSPACE_SCOUT_TREASURER)
		stray = next(link for link in workspace.links if link.label == "Bank Import Config").as_dict()
		stray.pop("name", None)
		# Strays land after a later section with a colliding idx, as seen on a migrated site.
		workspace.append("links", {**stray, "idx": 5})
		workspace.append("links", {**stray, "idx": 5})
		workspace.save(ignore_permissions=True)

		treasurer.ensure_banking_workspace_links()

		links = self._links()
		self.assertEqual([link.label for link in links].count("Bank Import Config"), 1)
		self.assertEqual(len({link.idx for link in links}), len(links))

	def test_bank_import_config_follows_the_banking_card_break(self):
		treasurer.ensure_banking_workspace_links()

		labels = [link.label for link in self._links()]
		banking = labels.index("Banking") if "Banking" in labels else None
		self.assertIsNotNone(banking)
		next_break = next(
			i for i, link in enumerate(self._links()) if i > banking and link.type == "Card Break"
		)
		self.assertIn("Bank Import Config", labels[banking:next_break])

	def test_built_sidebar_items_have_no_duplicates(self):
		treasurer.ensure_banking_workspace_links()
		workspace = frappe.get_doc("Workspace", WORKSPACE_SCOUT_TREASURER)

		items = treasurer._build_sidebar_items(workspace)

		links = Counter(
			(item["link_type"], item.get("link_to") or item.get("url"))
			for item in items
			if item["type"] == "Link"
		)
		self.assertEqual([link for link, count in links.items() if count > 1], [])
		self.assertTrue(all(item.get("icon") or item["child"] for item in items if item["type"] == "Link"))
