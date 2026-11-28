"""State machine for Scout Invoice Intake, run in a background job after each received email.

Each run reads the whole thread again (invoice files plus every message), so an answer to a
question is understood with the question that prompted it. See docs/design/invoice-intake.md.
"""

import html
import json
import re

import frappe
from frappe.utils import add_days, add_to_date, cstr, flt, getdate, now_datetime, strip_html_tags

from scout_manager.scout_manager.config.names import (
	DOCTYPE_INVOICE_INTAKE,
	DOCTYPE_INVOICE_INTAKE_SETTINGS,
	DOCTYPE_INVOICE_SENDER,
)
from scout_manager.scout_manager.invoice_intake import messages
from scout_manager.scout_manager.invoice_intake.extractor import (
	MEDIA_TYPES,
	Choices,
	InvoiceFile,
	ThreadMessage,
	extract_invoice,
)
from scout_manager.scout_manager.invoice_intake.purchase_invoice import (
	create_purchase_invoice,
	find_duplicate,
	intake_files,
	is_from_intake_sender,
)
from scout_manager.scout_manager.utils.cost_centers import get_unit_cost_centers

# Statuses the background job may still move forward. Needs Review belongs to the treasurer.
OPEN_STATUSES = ("Received", "Awaiting Info", "Error")
MAX_FILES = 5
# Inline images below this size are almost always email signatures and logos.
MIN_IMAGE_BYTES = 20 * 1024
MAX_SUPPLIERS_IN_PROMPT = 500
STALE_AFTER_DAYS = 7
# A run waits on the intake row lock while another run calls the model: try again a few times.
MAX_LOCK_RETRIES = 5
# Error intakes are retried once by the hourly job, after this delay.
RETRY_AFTER_MINUTES = 30
LINE_BREAK_TAGS = re.compile(r"<\s*(br|/p|/div|/li|/tr)\b[^>]*>", re.IGNORECASE)


def get_settings():
	return frappe.get_cached_doc(DOCTYPE_INVOICE_INTAKE_SETTINGS)


def on_communication_update(doc, method=None):
	"""doc_events hook: queue processing when an email arrives on an intake.

	Frappe saves a received Communication twice (insert, then again with its attachments) in
	the same transaction. The job runs after commit, so it sees the attachments. The job id is
	per email: a reply that arrives while an earlier email is still being read gets its own
	run, which waits for the intake lock and then reads the whole thread again. A run with
	nothing new to read returns early.
	"""
	if doc.reference_doctype != DOCTYPE_INVOICE_INTAKE or doc.sent_or_received != "Received":
		return
	if doc.communication_medium != "Email":
		return
	enqueue_processing(doc.reference_name, job_key=doc.name, enqueue_after_commit=True)


def enqueue_processing(intake, job_key, force=False, attempt=0, enqueue_after_commit=False):
	frappe.enqueue(
		"scout_manager.scout_manager.invoice_intake.processor.process_intake",
		queue="default",
		job_id=f"scout-invoice-intake::{intake}::{job_key}::{attempt}",
		deduplicate=True,
		enqueue_after_commit=enqueue_after_commit,
		intake=intake,
		force=force,
		attempt=attempt,
		job_key=job_key,
	)


def process_intake(intake, force=False, extractor=None, attempt=0, job_key=None):
	settings = get_settings()
	if not settings.enabled:
		return

	try:
		doc = frappe.get_doc(DOCTYPE_INVOICE_INTAKE, intake, for_update=True)
	except frappe.QueryTimeoutError:
		# Another run holds the intake while it waits for the model. Queue this one again
		# rather than lose the email it was started for.
		frappe.db.rollback()
		if attempt < MAX_LOCK_RETRIES:
			enqueue_processing(intake, job_key or "retry", force=force, attempt=attempt + 1)
		else:
			frappe.log_error(title=f"Scout Invoice Intake {intake}: lock timeout")
		return

	if doc.purchase_invoice:
		return
	if doc.status not in OPEN_STATUSES and not force:
		return

	latest = _latest_received_communication(doc.name)
	if latest and latest == doc.last_processed_communication and not force:
		return
	previous_status = doc.status
	previous_communication = doc.last_processed_communication
	doc.last_processed_communication = latest

	frappe.db.savepoint("scout_invoice_intake")
	try:
		_process(doc, settings, extractor or extract_invoice)
	except Exception as exc:
		frappe.db.rollback(save_point="scout_invoice_intake")
		frappe.log_error(title=f"Scout Invoice Intake {intake}")
		doc = frappe.get_doc(DOCTYPE_INVOICE_INTAKE, intake)
		# A first failure leaves the email unread so the hourly job tries it again (model
		# overloaded, timeout). A second failure on the same email marks it read.
		doc.last_processed_communication = latest if previous_status == "Error" else previous_communication
		doc.status = "Error"
		doc.error = cstr(exc)[:500]
		messages.notify_treasurer(doc, doc.error)

	# The background job commits when it returns.
	doc.save(ignore_permissions=True)


def _process(doc, settings, extractor):
	doc.error = None
	doc.review_reason = None
	doc.missing_fields = None

	sender = _resolve_sender(doc)
	if not sender:
		# No reply: an unknown address gets nothing back (spam, spoofing).
		doc.status = "Rejected"
		doc.review_reason = "Unknown or disabled sender"
		return
	doc.submitted_by = sender.name
	doc.company = (
		doc.company
		or sender.company
		or settings.default_company
		or frappe.defaults.get_global_default("company")
	)

	files = load_invoice_files(doc.name, settings)
	if not files:
		if _follow_ups_left(doc, settings):
			messages.ask_for_attachment(doc, settings)
			doc.follow_up_count += 1
			doc.status = "Awaiting Info"
		else:
			_needs_review(doc, "No invoice attachment")
		return

	choices = load_choices(doc.company)
	result = extractor(
		files,
		load_thread(doc.name),
		choices,
		model=settings.model or None,
		provider=settings.provider or None,
		received_on=_first_received_date(doc.name),
	)
	apply_extraction(doc, result, choices, sender)

	if not result.get("is_invoice"):
		_needs_review(doc, "The attachment does not look like an invoice")
		return

	if not doc.project and doc.project_to_create:
		_needs_review(doc, f"Project to create: {doc.project_to_create}")
		return

	missing = []
	if not doc.project:
		missing.append("project")
	if not doc.cost_center:
		missing.append("cost_center")
	if missing:
		doc.missing_fields = ", ".join(missing)
		if _follow_ups_left(doc, settings):
			messages.ask_for_context(doc, settings, missing, choices)
			doc.follow_up_count += 1
			doc.status = "Awaiting Info"
		else:
			_needs_review(doc, "No usable answer from the sender")
		return

	reasons = review_reasons(doc)
	if reasons:
		_needs_review(doc, "; ".join(reasons))
		return

	doc.purchase_invoice = create_purchase_invoice(doc, settings, ignore_permissions=True)
	doc.status = "Created"
	messages.confirm_received(doc, settings)


def review_reasons(doc):
	"""Why the treasurer must look before a Purchase Invoice can be created."""
	reasons = []
	if not doc.supplier:
		reasons.append(
			f"Unknown supplier: {doc.supplier_name_raw or '?'}"
			+ (f" ({doc.supplier_tax_id_raw})" if doc.supplier_tax_id_raw else "")
		)
	if flt(doc.grand_total) <= 0:
		reasons.append("Total not read or not positive")
	if not doc.bill_date:
		reasons.append("Invoice date not read")
	company_currency = frappe.get_cached_value("Company", doc.company, "default_currency")
	if doc.currency and company_currency and doc.currency != company_currency:
		reasons.append(f"Currency {doc.currency}")
	duplicate = find_duplicate(doc.supplier, doc.bill_no, company=doc.company)
	if duplicate:
		reasons.append(f"Already recorded in {duplicate}")
	return reasons


def apply_extraction(doc, result, choices, sender):
	"""Copy the model's values onto the intake, keeping only picks that exist."""
	previous_notes = cstr(json.loads(doc.extracted_json or "{}").get("notes")).strip()
	doc.extracted_json = json.dumps(result, ensure_ascii=False, indent=1, sort_keys=True)

	def pick(value, options):
		names = {option["name"] for option in options}
		return value if value in names else None

	doc.supplier = pick(result.get("supplier"), choices.suppliers)
	doc.supplier_name_raw = cstr(result.get("supplier_name"))[:140] or None
	doc.supplier_tax_id_raw = cstr(result.get("supplier_tax_id"))[:140] or None
	doc.bill_no = cstr(result.get("bill_no"))[:140] or None
	doc.bill_date = _safe_date(result.get("bill_date"))
	currency = cstr(result.get("currency")).upper()
	doc.currency = currency if currency and frappe.db.exists("Currency", currency) else None
	doc.grand_total = flt(result.get("grand_total")) or None
	doc.gst_amount = flt(result.get("gst_amount")) or None
	doc.qst_amount = flt(result.get("qst_amount")) or None
	doc.description = cstr(result.get("description"))[:500] or None
	doc.project = pick(result.get("project"), choices.projects)
	doc.project_to_create = None if doc.project else cstr(result.get("project_to_create"))[:140] or None
	doc.cost_center = pick(result.get("cost_center"), choices.cost_centers) or (
		sender.default_cost_center
		if any(option["name"] == sender.default_cost_center for option in choices.cost_centers)
		else None
	)
	notes = cstr(result.get("notes")).strip()
	if notes and notes != previous_notes:
		doc.add_comment("Comment", text=frappe.utils.escape_html(f"Lecture automatique : {notes}"))


def _safe_date(value):
	if not value:
		return None
	try:
		return getdate(value)
	except Exception:
		return None


def _needs_review(doc, reason):
	doc.status = "Needs Review"
	doc.review_reason = reason
	messages.notify_treasurer(doc, reason)


def _follow_ups_left(doc, settings):
	return (doc.follow_up_count or 0) < (settings.max_follow_ups or 0)


def _resolve_sender(doc):
	email = cstr(doc.sender).strip().lower()
	if not email:
		return None
	name = frappe.db.get_value(DOCTYPE_INVOICE_SENDER, {"email": email, "enabled": 1}, "name")
	return frappe.get_doc(DOCTYPE_INVOICE_SENDER, name) if name else None


def _first_received_date(intake):
	first = frappe.db.get_value(
		"Communication",
		{
			"reference_doctype": DOCTYPE_INVOICE_INTAKE,
			"reference_name": intake,
			"sent_or_received": "Received",
		},
		"communication_date",
		order_by="creation asc",
	)
	return getdate(first) if first else None


def _latest_received_communication(intake):
	return frappe.db.get_value(
		"Communication",
		{
			"reference_doctype": DOCTYPE_INVOICE_INTAKE,
			"reference_name": intake,
			"sent_or_received": "Received",
		},
		"name",
		order_by="creation desc",
	)


def load_invoice_files(intake, settings):
	max_bytes = (settings.max_file_size_mb or 10) * 1024 * 1024
	files = []
	for row in intake_files(intake):
		extension = cstr(row.file_name).rsplit(".", 1)[-1].lower() if "." in cstr(row.file_name) else ""
		media_type = MEDIA_TYPES.get(extension)
		if not media_type or not row.file_size or row.file_size > max_bytes:
			continue
		if media_type != "application/pdf" and row.file_size < MIN_IMAGE_BYTES:
			continue
		# File.get_content() decodes ASCII-only files (some PDFs) to str: read the bytes as stored.
		with open(frappe.get_doc("File", row.name).get_full_path(), "rb") as stored:
			content = stored.read()
		files.append(InvoiceFile(file_name=row.file_name, media_type=media_type, content=content))
		if len(files) >= MAX_FILES:
			break
	return files


def load_thread(intake):
	"""Our emails and the sender's, oldest first.

	Frappe files any email whose subject carries "(#<intake>)" on the intake, whoever sent it:
	received emails from another address are left out, so they cannot answer for the sender.
	"""
	intake_sender = frappe.db.get_value(DOCTYPE_INVOICE_INTAKE, intake, "sender")
	rows = frappe.get_all(
		"Communication",
		filters={
			"reference_doctype": DOCTYPE_INVOICE_INTAKE,
			"reference_name": intake,
			"communication_type": "Communication",
		},
		fields=["sent_or_received", "sender", "creation", "content", "subject"],
		order_by="creation asc",
	)
	return [
		ThreadMessage(
			from_sender=row.sent_or_received == "Received",
			sent_on=str(row.creation),
			text=f"Subject: {cstr(row.subject)}\n\n{html_to_text(row.content)}"[:8000],
		)
		for row in rows
		if row.sent_or_received != "Received" or is_from_intake_sender(row.sender, intake_sender)
	]


def html_to_text(content):
	"""Plain text that keeps line breaks, so numbered choices stay one per line."""
	text = LINE_BREAK_TAGS.sub("\n", cstr(content))
	return html.unescape(strip_html_tags(text)).strip()


def load_choices(company):
	projects = frappe.get_all(
		"Project",
		filters={"company": company, "status": "Open", "is_active": "Yes"},
		fields=["name", "project_name"],
		order_by="project_name asc",
	)
	cost_centers = [
		{"name": unit["name"], "cost_center_name": unit["cost_center_name"]}
		for unit in get_unit_cost_centers(company)
	]
	suppliers = frappe.get_all(
		"Supplier",
		filters={"disabled": 0},
		fields=["name", "supplier_name", "tax_id"],
		order_by="modified desc",
		limit=MAX_SUPPLIERS_IN_PROMPT,
	)
	return Choices(
		projects=[dict(row) for row in projects],
		cost_centers=cost_centers,
		suppliers=[{key: value for key, value in row.items() if value} for row in suppliers],
	)


def retry_failed_intakes():
	"""Hourly: read again, once, the intakes whose last run failed on an email still unread."""
	cutoff = add_to_date(now_datetime(), minutes=-RETRY_AFTER_MINUTES)
	for row in frappe.get_all(
		DOCTYPE_INVOICE_INTAKE,
		filters={"status": "Error", "modified": ["<", cutoff], "purchase_invoice": ["is", "not set"]},
		fields=["name", "last_processed_communication"],
	):
		latest = _latest_received_communication(row.name)
		if latest and latest != row.last_processed_communication:
			enqueue_processing(row.name, job_key=latest)


def expire_stale_requests():
	"""Daily: hand to the treasurer the intakes whose sender never answered."""
	cutoff = add_days(now_datetime(), -STALE_AFTER_DAYS)
	for name in frappe.get_all(
		DOCTYPE_INVOICE_INTAKE,
		filters={"status": "Awaiting Info", "modified": ["<", cutoff]},
		pluck="name",
	):
		doc = frappe.get_doc(DOCTYPE_INVOICE_INTAKE, name)
		_needs_review(doc, f"No answer from the sender after {STALE_AFTER_DAYS} days")
		doc.save(ignore_permissions=True)
