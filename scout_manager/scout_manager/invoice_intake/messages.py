"""Emails to the leader who sent the invoice, and desk alerts for the treasurer."""

import frappe
from frappe.utils import escape_html, fmt_money

from scout_manager.scout_manager.config.names import DOCTYPE_INVOICE_INTAKE, ROLE_SCOUT_TREASURER

TREASURER_ROLES = (ROLE_SCOUT_TREASURER, "Accounts Manager")


CORRECTION_LINE = "Si c'est mal classé, réponds à ce courriel avec le bon projet ou la bonne unité."


def _greeting(intake):
	"""Bonjour and the leader's first name; a business supplier gets no name."""
	supplier = intake.submitted_by and frappe.db.get_value(
		"Supplier", intake.submitted_by, ["supplier_name", "supplier_type"], as_dict=True
	)
	if supplier and supplier.supplier_type == "Individual" and supplier.supplier_name:
		return f"Bonjour {escape_html(supplier.supplier_name.split(' ')[0])},"
	return "Bonjour,"


def _label(options, name, label_key):
	return next((option[label_key] for option in options if option["name"] == name), name)


def _classification(intake, choices):
	"""The unit and project the invoice is filed under, the unknown one left out."""
	lines = []
	if intake.cost_center:
		lines.append(
			f"Unité : {escape_html(_label(choices.cost_centers, intake.cost_center, 'cost_center_name'))}"
		)
	if intake.project:
		lines.append(f"Projet : {escape_html(_label(choices.projects, intake.project, 'project_name'))}")
	return "<br>".join(lines)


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
	sections = [
		_greeting(intake),
		f"J'ai bien reçu ta facture {_invoice_summary(intake)}. Pour la classer, il me manque une information.",
	]
	classification = _classification(intake, choices)
	if classification:
		sections.append(f"Je l'ai classée ainsi :<br>{classification}<br>{CORRECTION_LINE}")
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
	_send(
		intake,
		settings,
		"<br><br>".join(
			[
				_greeting(intake),
				"Je n'ai pas trouvé de facture dans ton courriel. Réponds à ce courriel en joignant "
				"la facture en PDF ou en photo (JPG ou PNG).",
				"Merci!<br>La trésorerie",
			]
		),
	)


PHOTO_RULES = (
	"<b>Pour des photos faciles à lire :</b><br>"
	"- un reçu par photo;<br>"
	"- le reçu à l'endroit, en entier, bien à plat et éclairé;<br>"
	"- la date et le total lisibles."
)


# Why a photo is asked again (processor.photos_to_retake).
RETAKE_SEVERAL = "several"
RETAKE_NO_DATE = "no_date"


def ask_for_retake(intake, settings, retakes):
	"""Photos the mailbox cannot read well: the leader sends all the photos of the expense again,
	following the rules, since new photos replace every earlier one."""
	no_date_only = all(retake.kind == RETAKE_NO_DATE for retake in retakes)
	sections = [
		_greeting(intake),
		"J'ai bien reçu ton courriel, mais je ne peux pas lire certaines photos correctement :<br>"
		+ "<br>".join(f"- {escape_html(retake.message)}" for retake in retakes),
		PHOTO_RULES,
		"Réponds à ce courriel en joignant de nouveau <b>toutes</b> les photos de cette dépense, "
		"pas seulement celles à refaire : elles remplaceront les précédentes.",
	]
	if no_date_only:
		sections.append(
			"Si la date n'est pas imprimée sur le reçu, écris-la simplement dans ta réponse, sans photo."
		)
	sections.append("Merci!<br>La trésorerie")
	_send(intake, settings, "<br><br>".join(sections))


def confirm_received(intake, settings, choices, corrected=False):
	opening = (
		f"C'est corrigé : ta facture {_invoice_summary(intake)} est maintenant classée ainsi :"
		if corrected
		else f"Merci! Ta facture {_invoice_summary(intake)} est enregistrée et attend l'approbation "
		"du trésorier. Je l'ai classée ainsi :"
	)
	_send(
		intake,
		settings,
		"<br><br>".join(
			[
				_greeting(intake),
				f"{opening}<br>{_classification(intake, choices)}",
				CORRECTION_LINE,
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
