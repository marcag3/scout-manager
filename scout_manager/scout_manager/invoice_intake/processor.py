"""State machine for Scout Invoice Intake, run in a background job after each received email.

Each run reads the whole thread again (invoice files plus every message), so an answer to a
question is understood with the question that prompted it. See docs/design/invoice-intake.md.
"""

import html
import json
import re

import frappe
from frappe.utils import add_days, add_to_date, cstr, flt, getdate, now_datetime, strip_html_tags

from scout_manager.scout_manager.accounting.cost_center import get_cost_center_for_party
from scout_manager.scout_manager.config.names import (
	DOCTYPE_INVOICE_INTAKE,
	DOCTYPE_INVOICE_INTAKE_SETTINGS,
	INVOICE_KEYWORDS_FIELD,
)
from scout_manager.scout_manager.invoice_intake import messages
from scout_manager.scout_manager.invoice_intake.extractor import (
	Choices,
	InvoiceFile,
	ThreadMessage,
	extract_invoice,
)
from scout_manager.scout_manager.invoice_intake.purchase_invoice import (
	build_purchase_invoice,
	create_purchase_invoice,
	find_duplicate,
	intake_files,
	is_from_intake_sender,
	media_type,
	required_missing,
	set_tax_dimensions,
	total_gap,
)
from scout_manager.scout_manager.utils.cost_centers import get_unit_cost_centers

# Statuses the background job may still move forward. Needs Review belongs to the treasurer.
OPEN_STATUSES = ("Received", "Awaiting Info", "Error")
# Files sent to the model per run. An email with more goes to the treasurer.
MAX_FILES = 5
STALE_AFTER_DAYS = 7
# How old a receipt usually is when a leader sends it in, for reading ambiguous dates.
PLAUSIBLE_RECEIPT_AGE_DAYS = 60
# A run waits on the intake row lock while another run calls the model: try again a few times.
MAX_LOCK_RETRIES = 5
# Error intakes are retried once by the hourly job, after this delay.
RETRY_AFTER_MINUTES = 30
LINE_BREAK_TAGS = re.compile(r"<\s*(br|/p|/div|/li|/tr)\b[^>]*>", re.IGNORECASE)
# Headers mail clients put above a forwarded message (Gmail, Outlook, Apple Mail, in English
# and French), then the "From:" line of the forwarded message.
FORWARD_MARKER = re.compile(
	r"forwarded message|message transféré|original message|message d'origine|"
	r"begin forwarded message|début du message réexpédié",
	re.IGNORECASE,
)
FORWARDED_FROM = re.compile(r"^\s*(?:de|from)\s*:(.*)$", re.IGNORECASE | re.MULTILINE)
EMAIL_ADDRESS = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")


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

	latest = _latest_received_communication(doc.name)
	if doc.purchase_invoice:
		if latest and latest != doc.last_processed_communication:
			doc.last_processed_communication = latest
			_read_reply_after_creation(doc, settings, extractor or extract_invoice)
			doc.save(ignore_permissions=True)
		return
	if doc.status not in OPEN_STATUSES and not force:
		return

	if latest and latest == doc.last_processed_communication and not force:
		return
	previous_status = doc.status
	previous_communication = doc.last_processed_communication
	doc.last_processed_communication = latest

	frappe.db.savepoint("scout_invoice_intake")
	try:
		_process(doc, settings, extractor or extract_invoice, force=force)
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


def _process(doc, settings, extractor, force=False):
	doc.error = None
	doc.review_reason = None
	doc.missing_fields = None

	forwarded = is_forwarding_address(doc.sender, settings)
	if forwarded:
		doc.original_sender = forwarded_sender(_first_received_content(doc.name))
	suppliers = find_sender_suppliers(leader_address(doc))
	if not suppliers:
		if forwarded:
			# A trusted mailbox forwarded it: the treasurer finds the leader.
			_needs_review(
				doc, f"Forwarded: no enabled Supplier has the address {doc.original_sender or '(not found)'}"
			)
			return
		# No reply: an address no supplier carries gets nothing back (spam, spoofing).
		doc.status = "Rejected"
		doc.review_reason = "Unknown sender: no enabled Supplier has this email"
		return
	# The supplier is the leader who is paid back, not the store on the receipt. An address
	# several suppliers share is left for the treasurer to settle (review_reasons).
	doc.submitted_by = suppliers[0] if len(suppliers) == 1 else None
	doc.supplier = doc.supplier or doc.submitted_by
	doc.company = doc.company or settings.default_company or frappe.defaults.get_global_default("company")

	rows = intake_files(doc.name, settings)
	files = read_files(rows, settings)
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
		flow_model=settings.model or None,
		received_on=_first_received_date(doc.name),
	)
	apply_extraction(doc, result, choices, received_on=_first_received_date(doc.name))

	if not result.get("is_invoice"):
		_needs_review(doc, "The attachment does not look like an invoice")
		return

	if len(rows) > MAX_FILES:
		_needs_review(doc, f"{len(rows)} files: only the first {MAX_FILES} were read")
		return

	if doc.retake_after and doc.photos_before_retake and len(rows) < doc.photos_before_retake:
		# The leader was asked for all the photos again: fewer would leave receipts out.
		_needs_review(
			doc, f"{len(rows)} files sent again after the retake request, {doc.photos_before_retake} before"
		)
		return

	retakes = photos_to_retake(result.get("receipts") or [], files)
	if retakes:
		# Only the leader can take a photo again: not for a PDF, nor once the treasurer reprocesses.
		if not force and all(retake.on_photo for retake in retakes) and _follow_ups_left(doc, settings):
			messages.ask_for_retake(doc, settings, retakes)
			doc.follow_up_count += 1
			# The email just read: photos received after it replace those read here.
			doc.retake_after = doc.last_processed_communication
			doc.photos_before_retake = len(rows)
			doc.status = "Awaiting Info"
		else:
			_needs_review(doc, "; ".join(retake.reason for retake in retakes))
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

	reasons = review_reasons(doc, settings)
	if reasons:
		_needs_review(doc, "; ".join(reasons))
		return

	doc.purchase_invoice = create_purchase_invoice(doc, settings, ignore_permissions=True)
	doc.status = "Created"
	messages.confirm_received(doc, settings, choices)


def _read_reply_after_creation(doc, settings, extractor):
	"""The confirmation asks the leader to say so when the unit or project is wrong.

	A correction moves a draft Purchase Invoice to the new unit or project. Once the treasurer
	has submitted it, the treasurer is told instead.
	"""
	frappe.db.savepoint("scout_invoice_intake_reply")
	try:
		choices = load_choices(doc.company)
		result = extractor(
			load_invoice_files(doc.name, settings),
			load_thread(doc.name),
			choices,
			flow_model=settings.model or None,
			received_on=_first_received_date(doc.name),
		)
		project = _pick(result.get("project"), choices.projects) or doc.project
		cost_center = _pick(result.get("cost_center"), choices.cost_centers) or doc.cost_center
		if (project, cost_center) == (doc.project, doc.cost_center):
			return
		pi = frappe.get_doc("Purchase Invoice", doc.purchase_invoice)
		if pi.docstatus != 0:
			messages.notify_treasurer(
				doc,
				f"Correction asked after approval of {pi.name}: project {project}, cost center {cost_center}",
			)
			return
		pi.project, pi.cost_center = project, cost_center
		for item in pi.items:
			item.project, item.cost_center = project, cost_center
		set_tax_dimensions(pi, project, cost_center)
		pi.flags.ignore_permissions = True
		pi.save()
		doc.project, doc.cost_center = project, cost_center
		messages.confirm_received(doc, settings, choices, corrected=True)
	except Exception:
		frappe.db.rollback(save_point="scout_invoice_intake_reply")
		frappe.log_error(title=f"Scout Invoice Intake {doc.name}: reply after creation")
		messages.notify_treasurer(doc, "The leader answered after the Purchase Invoice was created")


def review_reasons(doc, settings):
	"""Why the treasurer must look before a Purchase Invoice can be created."""
	reasons = []
	if not doc.supplier:
		suppliers = find_sender_suppliers(leader_address(doc))
		reasons.append(
			f"Several suppliers have this email: {', '.join(suppliers)}"
			if len(suppliers) > 1
			else "No supplier set"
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
	if settings.taxes_and_charges and not doc.items:
		reasons.append("Items not read: the taxes cannot be computed")
	if not reasons and not required_missing(doc, settings):
		pi = build_purchase_invoice(doc, settings)
		if total_gap(pi, doc):
			reasons.append(
				f"Total computed with taxes {flt(pi.grand_total):.2f} differs from the receipt total "
				f"{flt(doc.grand_total):.2f}: check the items and their taxes"
			)
	return reasons


def apply_extraction(doc, result, choices, received_on=None):
	"""Copy the model's values onto the intake, keeping only picks that exist."""
	previous_notes = cstr(json.loads(doc.extracted_json or "{}").get("notes")).strip()
	doc.extracted_json = json.dumps(result, ensure_ascii=False, indent=1, sort_keys=True)

	invoice = merge_receipts(result.get("receipts") or [], received_on)
	doc.supplier_name_raw = invoice.supplier_name[:140] or None
	doc.supplier_tax_id_raw = invoice.supplier_tax_id[:140] or None
	doc.bill_no = invoice.bill_no[:140] or None
	doc.bill_date = invoice.bill_date
	doc.currency = invoice.currency if invoice.currency and frappe.db.exists("Currency", invoice.currency) else None
	doc.grand_total = invoice.grand_total
	doc.gst_amount = invoice.gst_amount
	doc.qst_amount = invoice.qst_amount
	doc.description = cstr(result.get("description"))[:500] or None
	doc.set("items", invoice["items"])
	doc.project = _pick(result.get("project"), choices.projects)
	doc.project_to_create = None if doc.project else cstr(result.get("project_to_create"))[:140] or None
	# Without a unit in the emails, the unit of the leader's Supplier Group.
	doc.cost_center = _pick(result.get("cost_center"), choices.cost_centers) or _pick(
		get_cost_center_for_party("Supplier", doc.supplier), choices.cost_centers
	)
	notes = cstr(result.get("notes")).strip()
	if notes and notes != previous_notes:
		doc.add_comment("Comment", text=frappe.utils.escape_html(f"Lecture automatique : {notes}"))


def photos_to_retake(receipts, files):
	"""What the leader must photograph again: one receipt per photo, with its date visible.

	Each retake has a `kind` (messages.RETAKE_SEVERAL or RETAKE_NO_DATE) and says whether the receipt is
	`on_photo`. A PDF may hold several invoices; a photo of several receipts side by side is
	misread. A receipt without a date on a PDF cannot be photographed again: the treasurer looks.
	"""

	def photo(receipt):
		index = receipt.get("attachment")
		if isinstance(index, int) and 1 <= index <= len(files) and files[index - 1].media_type.startswith("image/"):
			return index
		return None

	retakes = []
	on_photo = {}
	for receipt in receipts:
		if photo(receipt):
			on_photo.setdefault(photo(receipt), []).append(receipt)
	for index, found in sorted(on_photo.items()):
		if len(found) > 1:
			name = files[index - 1].file_name
			retakes.append(
				frappe._dict(
					kind=messages.RETAKE_SEVERAL,
					on_photo=True,
					reason=f"Several receipts on {name}",
					message=f"La photo « {name} » montre plusieurs reçus.",
				)
			)
	for receipt in receipts:
		if not receipt.get("bill_date"):
			store = cstr(receipt.get("supplier_name")).strip()
			retakes.append(
				frappe._dict(
					kind=messages.RETAKE_NO_DATE,
					# The model may not say which file a receipt is on: with only photos, it is one.
					on_photo=bool(photo(receipt))
					or (bool(files) and all(file.media_type.startswith("image/") for file in files)),
					reason=f"No date on the receipt of {store or 'a store'}",
					message=f"La date du reçu{f' de {store}' if store else ''} ne se voit pas.",
				)
			)
	return retakes


def merge_receipts(receipts, received_on=None):
	"""The receipts of one email as one invoice: the leader is paid back for all of them.

	Totals and taxes add up; a receipt whose total was not read leaves the total unread, so
	the treasurer looks. The date is the latest purchase. With several stores, each item keeps
	its store for the Purchase Invoice line.
	"""
	several = len(receipts) > 1

	def joined(key, separator):
		return separator.join(dict.fromkeys(cstr(r.get(key)).strip() for r in receipts if r.get(key)))

	def total(key, required=False):
		values = [r.get(key) for r in receipts]
		if required and (not values or any(value is None for value in values)):
			return None
		return flt(sum(flt(value) for value in values if value is not None), 2) or None

	dates = [plausible_bill_date(_safe_date(r.get("bill_date")), received_on) for r in receipts]
	dates = [day for day in dates if day]
	currencies = list(dict.fromkeys(cstr(r.get("currency")).upper() for r in receipts if r.get("currency")))
	return frappe._dict(
		supplier_name=joined("supplier_name", ", "),
		supplier_tax_id="" if several else joined("supplier_tax_id", ""),
		bill_no=joined("bill_no", " / "),
		bill_date=max(dates) if dates else None,
		# Receipts in another currency than the company's go to the treasurer (review_reasons).
		currency=next((c for c in currencies if c != "CAD"), currencies[0] if currencies else ""),
		grand_total=total("grand_total", required=True),
		gst_amount=total("gst_amount"),
		qst_amount=total("qst_amount"),
		items=[
			{
				"store": cstr(receipt.get("supplier_name"))[:140] if several else None,
				"description": cstr(item["description"])[:140],
				"amount": flt(item["amount"]),
				"taxable": item["taxable"],
			}
			for receipt in receipts
			for item in receipt.get("items") or []
		],
	)


def _pick(value, options):
	"""The value when it names one of the options, else None: the model's picks are not trusted."""
	return value if value in {option["name"] for option in options} else None


def plausible_bill_date(bill_date, received_on):
	"""The read date, or its day and month swapped when only the swap is plausible.

	Receipts print 06/11/26 for both June 11 and November 6. A purchase is sent in within
	weeks: when the read date is far from the received date (or after it) and the swapped
	one falls in those weeks, the model read the wrong order.
	"""
	if not bill_date or not received_on:
		return bill_date
	received_on = getdate(received_on)

	def plausible(day):
		return add_days(received_on, -PLAUSIBLE_RECEIPT_AGE_DAYS) <= day <= received_on

	if plausible(bill_date) or bill_date.day > 12:
		return bill_date
	try:
		swapped = bill_date.replace(month=bill_date.day, day=bill_date.month)
	except ValueError:
		return bill_date
	return swapped if plausible(swapped) else bill_date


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


def is_forwarding_address(email, settings):
	"""The sender is a mailbox that only forwards invoices (Forwarding Addresses setting)."""
	addresses = {line.strip().lower() for line in cstr(settings.forwarding_addresses).splitlines()}
	return cstr(email).strip().lower() in addresses - {""}


def leader_address(doc):
	"""The address that identifies the leader: the forwarded message's sender, else the sender."""
	return doc.original_sender or doc.sender


def forwarded_sender(content):
	"""The address on the first "From:" line of a forwarded message, else None."""
	text = html_to_text(content)
	marker = FORWARD_MARKER.search(text)
	for line in FORWARDED_FROM.finditer(text, marker.end() if marker else 0):
		address = EMAIL_ADDRESS.search(line.group(1))
		if address:
			return address.group(0).lower()
	return None


def _first_received_content(intake):
	return frappe.db.get_value(
		"Communication",
		{
			"reference_doctype": DOCTYPE_INVOICE_INTAKE,
			"reference_name": intake,
			"sent_or_received": "Received",
		},
		"content",
		order_by="creation asc",
	)


def find_sender_suppliers(email):
	"""Enabled Suppliers that carry this address: on a linked Contact, or as their own email."""
	email = cstr(email).strip().lower()
	if not email:
		return []
	contacts = frappe.get_all(
		"Contact Email", filters={"email_id": email, "parenttype": "Contact"}, pluck="parent"
	)
	names = frappe.get_all("Supplier", filters={"email_id": email}, pluck="name")
	if contacts:
		names += frappe.get_all(
			"Dynamic Link",
			filters={"parenttype": "Contact", "parent": ["in", contacts], "link_doctype": "Supplier"},
			pluck="link_name",
		)
	enabled = set(frappe.get_all("Supplier", filters={"name": ["in", names], "disabled": 0}, pluck="name"))
	return sorted(enabled)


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
	return read_files(intake_files(intake, settings), settings)


def read_files(rows, settings):
	"""The contents of the first MAX_FILES of `rows` (from intake_files), for the model."""
	files = []
	for row in rows[:MAX_FILES]:
		# File.get_content() decodes ASCII-only files (some PDFs) to str: read the bytes as stored.
		with open(frappe.get_doc("File", row.name).get_full_path(), "rb") as stored:
			content = stored.read()
		files.append(InvoiceFile(file_name=row.file_name, media_type=media_type(row, settings), content=content))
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
		fields=["name", "project_name", INVOICE_KEYWORDS_FIELD],
		order_by="project_name asc",
	)
	units = get_unit_cost_centers(company)
	keywords = dict(
		frappe.get_all(
			"Cost Center",
			filters={"name": ["in", [unit["name"] for unit in units]]},
			fields=["name", INVOICE_KEYWORDS_FIELD],
			as_list=True,
		)
	)
	cost_centers = [
		{
			"name": unit["name"],
			"cost_center_name": unit["cost_center_name"],
			**({"keywords": keywords[unit["name"]]} if keywords.get(unit["name"]) else {}),
		}
		for unit in units
	]
	return Choices(
		projects=[
			{
				"name": row.name,
				"project_name": row.project_name,
				**({"keywords": row.get(INVOICE_KEYWORDS_FIELD)} if row.get(INVOICE_KEYWORDS_FIELD) else {}),
			}
			for row in projects
		],
		cost_centers=cost_centers,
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
