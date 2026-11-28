"""Compare a provider's reading of real invoices with what the treasurer recorded.

Read-only: it reads submitted Purchase Invoices and their attachments, calls the model,
and prints how each value compares. Every call is billed on the provider's API key.

    bench --site <site> execute \
        scout_manager.scout_manager.invoice_intake.evaluate.compare \
        --kwargs '{"provider": "Mistral", "limit": 5}'

    bench --site <site> execute \
        scout_manager.scout_manager.invoice_intake.evaluate.read_folder \
        --kwargs '{"folder": "/workspace/development/factures-test", "provider": "Mistral"}'
"""

import json
import os
import time

import frappe
from frappe.utils import flt, getdate

from scout_manager.scout_manager.invoice_intake.extractor import (
	MEDIA_TYPES,
	ExtractionError,
	InvoiceFile,
	extract_invoice,
)
from scout_manager.scout_manager.invoice_intake.processor import load_choices

MAX_BYTES = 10 * 1024 * 1024


def _sample(limit, company):
	"""Most recent submitted Purchase Invoices with one readable attachment each."""
	rows = frappe.get_all(
		"Purchase Invoice",
		filters={"docstatus": 1, "company": company},
		fields=[
			"name",
			"supplier",
			"bill_no",
			"bill_date",
			"posting_date",
			"grand_total",
			"project",
			"cost_center",
		],
		order_by="posting_date desc",
		limit=limit * 5,
	)
	picked = []
	for row in rows:
		files = frappe.get_all(
			"File",
			filters={"attached_to_doctype": "Purchase Invoice", "attached_to_name": row.name},
			fields=["name", "file_name", "file_size"],
			order_by="creation asc",
		)
		for file in files:
			extension = (file.file_name or "").rsplit(".", 1)[-1].lower()
			if extension in MEDIA_TYPES and file.file_size and file.file_size <= MAX_BYTES:
				row.file = file
				picked.append(row)
				break
		if len(picked) >= limit:
			break
	return picked


def _date_from_name(file_name):
	"""Phone photos are named YYYYMMDD_HHMMSS: use that as the received date, else today."""
	digits = file_name[:8]
	if digits.isdigit():
		try:
			return getdate(f"{digits[:4]}-{digits[4:6]}-{digits[6:]}")
		except Exception:
			return None
	return None


def _read_file(file):
	doc = frappe.get_doc("File", file.name)
	with open(doc.get_full_path(), "rb") as stored:
		content = stored.read()
	extension = file.file_name.rsplit(".", 1)[-1].lower()
	return InvoiceFile(file_name=file.file_name, media_type=MEDIA_TYPES[extension], content=content)


def _same_date(read, recorded):
	if not read or not recorded:
		return None
	try:
		return getdate(read) == getdate(recorded)
	except Exception:
		return False


def read_folder(folder, provider="Mistral", model=None, company=None):
	"""Read every invoice file in a folder and print what the model found, one file per call.

	For invoices that are not attached in this site (a dev copy without files). The folder
	path is as seen by the bench, e.g. /workspace/development/factures-test.
	"""
	company = (
		company or frappe.defaults.get_global_default("company") or frappe.get_all("Company", pluck="name")[0]
	)
	choices = load_choices(company)
	results = []
	for file_name in sorted(os.listdir(folder)):
		extension = file_name.rsplit(".", 1)[-1].lower() if "." in file_name else ""
		path = os.path.join(folder, file_name)
		if extension not in MEDIA_TYPES or not os.path.isfile(path) or os.path.getsize(path) > MAX_BYTES:
			continue
		with open(path, "rb") as stored:
			invoice = InvoiceFile(
				file_name=file_name, media_type=MEDIA_TYPES[extension], content=stored.read()
			)
		started = time.monotonic()
		try:
			read = extract_invoice(
				[invoice], [], choices, model=model, provider=provider, received_on=_date_from_name(file_name)
			)
		except Exception as exc:
			entry = {"file": file_name, "error": f"{type(exc).__name__}: {str(exc)[:300]}"}
			print(f"{file_name}: ERROR {entry['error']}")
		else:
			entry = {"file": file_name, "seconds": round(time.monotonic() - started, 1), **read}
			print(
				f"{file_name}: {read['supplier_name']} | supplier match {read['supplier']} | "
				f"{read['bill_date']} | no {read['bill_no']} | total {read['grand_total']} "
				f"(TPS {read['gst_amount']}, TVQ {read['qst_amount']}) | {read['description']} | "
				f"{entry['seconds']}s" + (f" | notes: {read['notes']}" if read["notes"] else "")
			)
		results.append(entry)

	out_path = os.path.join(
		frappe.utils.get_bench_path(), "logs", f"invoice_intake_folder_{provider.lower()}.json"
	)
	with open(out_path, "w", encoding="utf-8") as out:
		json.dump(results, out, ensure_ascii=False, indent=1, default=str)
	print(f"{len(results)} files. Details: {out_path}")
	return len(results)


def compare(provider="Mistral", limit=5, model=None, company=None):
	company = (
		company or frappe.defaults.get_global_default("company") or frappe.get_all("Company", pluck="name")[0]
	)
	choices = load_choices(company)
	results = []

	for row in _sample(int(limit), company):
		started = time.monotonic()
		entry = {"purchase_invoice": row.name, "file": row.file.file_name}
		try:
			read = extract_invoice(
				[_read_file(row.file)],
				[],
				choices,
				model=model,
				provider=provider,
				received_on=row.posting_date,
			)
		except (ExtractionError, Exception) as exc:
			entry["error"] = f"{type(exc).__name__}: {str(exc)[:300]}"
			results.append(entry)
			print(f"{row.name}: ERROR {entry['error']}")
			continue

		entry.update(
			{
				"seconds": round(time.monotonic() - started, 1),
				"is_invoice": read["is_invoice"],
				"total": {"read": read["grand_total"], "recorded": flt(row.grand_total)},
				"total_ok": read["grand_total"] is not None
				and abs(flt(read["grand_total"]) - flt(row.grand_total)) < 0.01,
				"date": {"read": read["bill_date"], "recorded": str(row.bill_date or row.posting_date)},
				"date_ok": _same_date(read["bill_date"], row.bill_date or row.posting_date),
				"supplier": {
					"read": read["supplier"],
					"as_printed": read["supplier_name"],
					"recorded": row.supplier,
				},
				"supplier_ok": read["supplier"] == row.supplier,
				"bill_no": {"read": read["bill_no"], "recorded": row.bill_no},
				"project": {"read": read["project"], "recorded": row.project},
				"cost_center": {"read": read["cost_center"], "recorded": row.cost_center},
				"gst": read["gst_amount"],
				"qst": read["qst_amount"],
				"description": read["description"],
				"notes": read["notes"],
			}
		)
		results.append(entry)
		print(
			f"{row.name}: total {'OK' if entry['total_ok'] else 'NO'} "
			f"({read['grand_total']} vs {flt(row.grand_total)}), "
			f"date {'OK' if entry['date_ok'] else 'NO'}, "
			f"supplier {'OK' if entry['supplier_ok'] else 'NO'} "
			f"({read['supplier'] or read['supplier_name']} vs {row.supplier}), {entry['seconds']}s"
		)

	done = [entry for entry in results if "error" not in entry]
	summary = {
		"provider": provider,
		"model": model,
		"invoices": len(results),
		"errors": len(results) - len(done),
		"total_ok": sum(1 for entry in done if entry["total_ok"]),
		"date_ok": sum(1 for entry in done if entry["date_ok"]),
		"supplier_ok": sum(1 for entry in done if entry["supplier_ok"]),
	}
	print(json.dumps(summary, ensure_ascii=False))

	path = os.path.join(frappe.utils.get_bench_path(), "logs", f"invoice_intake_eval_{provider.lower()}.json")
	with open(path, "w", encoding="utf-8") as out:
		json.dump({"summary": summary, "results": results}, out, ensure_ascii=False, indent=1, default=str)
	print(f"Details: {path}")
	return summary
