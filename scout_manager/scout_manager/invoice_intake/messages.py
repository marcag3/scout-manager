"""Emails to the leader who sent the invoice, and desk alerts for the treasurer."""

import frappe
from frappe.utils import escape_html, fmt_money

from scout_manager.scout_manager.config.names import (
	DOCTYPE_INVOICE_INTAKE,
	DOCTYPE_INVOICE_SENDER,
	ROLE_SCOUT_TREASURER,
)

TREASURER_ROLES = (ROLE_SCOUT_TREASURER, "Accounts Manager")


def _first_name(intake):
	full_name = frappe.db.get_value(DOCTYPE_INVOICE_SENDER, intake.submitted_by, "full_name") or ""
	return full_name.split(" ")[0] if full_name else ""


def _numbered(options, label_key):
	lines = []
	for index, option in enumerate(options, start=1):
		lines.append(f"{index}. {escape_html(option[label_key])}")
	return "<br>".join(lines)


def _invoice_summary(intake):
	parts = []
	if intake.supplier_name_raw:
		parts.append(f"de {escape_html(intake.supplier_name_raw)}")
	if intake.grand_total:
		parts.append(f"({fmt_money(intake.grand_total, currency=intake.currency or None)})")
	return " ".join(parts)


def _send(intake, settings, body_html):
	from frappe.core.doctype.communication.email import make

	email_id = frappe.db.get_value("Email Account", settings.email_account, "email_id")
	last_received = frappe.db.get_value(
		"Communication",
		{
			"reference_doctype": DOCTYPE_INVOICE_INTAKE,
			"reference_name": intake.name,
			"sent_or_received": "Received",
		},
		"name",
		order_by="creation desc",
	)
	subject = intake.subject or "Facture"
	if not subject.lower().startswith("re:"):
		subject = f"Re: {subject}"
	# Frappe falls back to the "(#name)" suffix to thread a reply whose headers were lost.
	subject = f"{subject} (#{intake.name})"

	make(
		doctype=DOCTYPE_INVOICE_INTAKE,
		name=intake.name,
		subject=subject,
		content=body_html,
		sender=email_id,
		recipients=[intake.sender],
		send_email=True,
		in_reply_to=last_received,
	)


def ask_for_context(intake, settings, missing, choices):
	greeting = f"Bonjour {escape_html(_first_name(intake))}," if _first_name(intake) else "Bonjour,"
	sections = [
		greeting,
		f"J'ai bien reçu ta facture {_invoice_summary(intake)}. Pour la classer, il me manque une information.",
	]
	if "project" in missing:
		sections.append(
			"<b>Projet</b> — réponds avec le numéro :<br>"
			+ _numbered(choices.projects, "project_name")
			+ "<br>Si le projet n'est pas dans la liste, écris son nom : le trésorier le créera."
		)
	if "cost_center" in missing:
		sections.append(
			"<b>Unité</b> — réponds avec le numéro :<br>"
			+ _numbered(choices.cost_centers, "cost_center_name")
		)
	sections.append("Réponds simplement à ce courriel, par exemple « projet 2, unité 1 ».")
	sections.append("Merci!<br>La trésorerie")
	_send(intake, settings, "<br><br>".join(sections))


def ask_for_attachment(intake, settings):
	greeting = f"Bonjour {escape_html(_first_name(intake))}," if _first_name(intake) else "Bonjour,"
	_send(
		intake,
		settings,
		"<br><br>".join(
			[
				greeting,
				"Je n'ai pas trouvé de facture dans ton courriel. Réponds à ce courriel en joignant "
				"la facture en PDF ou en photo (JPG ou PNG).",
				"Merci!<br>La trésorerie",
			]
		),
	)


def confirm_received(intake, settings):
	greeting = f"Bonjour {escape_html(_first_name(intake))}," if _first_name(intake) else "Bonjour,"
	_send(
		intake,
		settings,
		"<br><br>".join(
			[
				greeting,
				f"Merci! Ta facture {_invoice_summary(intake)} est enregistrée et attend l'approbation "
				"du trésorier.",
				"La trésorerie",
			]
		),
	)


def treasurer_users():
	users = frappe.get_all(
		"Has Role",
		filters={"role": ["in", TREASURER_ROLES], "parenttype": "User"},
		pluck="parent",
		distinct=True,
	)
	return [
		user
		for user in users
		if user not in ("Administrator", "Guest") and frappe.db.get_value("User", user, "enabled")
	]


def notify_treasurer(intake, reason):
	from frappe.desk.doctype.notification_log.notification_log import enqueue_create_notification

	users = treasurer_users()
	if not users:
		return
	enqueue_create_notification(
		users,
		{
			"type": "Alert",
			"subject": f"Facture reçue à vérifier ({intake.name}) : {escape_html(reason)}",
			"document_type": DOCTYPE_INVOICE_INTAKE,
			"document_name": intake.name,
			"from_user": "Administrator",
		},
	)
