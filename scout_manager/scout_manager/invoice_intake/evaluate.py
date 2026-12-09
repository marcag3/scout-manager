"""Compare a Flow Model's reading of real invoices with what the treasurer recorded.

Read-only: it reads submitted Purchase Invoices and their attachments, calls the model,
and prints how each value compares. Every call is billed on the Flow Model's API key.

    bench --site <site> execute \
        scout_manager.scout_manager.invoice_intake.evaluate.compare \
        --kwargs '{"flow_model": "mistral-medium-latest", "limit": 5}'

    bench --site <site> execute \
        scout_manager.scout_manager.invoice_intake.evaluate.read_folder \
        --kwargs '{"folder": "/workspace/development/factures-test", "flow_model": "mistral-medium-latest"}'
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
from scout_manager.scout_manager.invoice_intake.processor import (
	_safe_date,
	load_choices,
	merge_receipts,
	plausible_bill_date,
)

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


def read_folder(folder, flow_model, company=None):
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
			read = _flat(
				extract_invoice(
					[invoice], [], choices, flow_model=flow_model, received_on=_date_from_name(file_name)
				),
				_date_from_name(file_name),
			)
		except Exception as exc:
			entry = {"file": file_name, "error": f"{type(exc).__name__}: {str(exc)[:300]}"}
			print(f"{file_name}: ERROR {entry['error']}")
		else:
			entry = {"file": file_name, "seconds": round(time.monotonic() - started, 1), **read}
			print(
				f"{file_name}: {read['supplier_name']} | project {read['project']} | "
				f"{read['bill_date']} | no {read['bill_no']} | total {read['grand_total']} "
				f"(TPS {read['gst_amount']}, TVQ {read['qst_amount']}) | {read['description']} | "
				f"{entry['seconds']}s" + (f" | notes: {read['notes']}" if read["notes"] else "")
			)
		results.append(entry)

	out_path = os.path.join(
		frappe.utils.get_bench_path(), "logs", f"invoice_intake_folder_{frappe.scrub(flow_model)}.json"
	)
	with open(out_path, "w", encoding="utf-8") as out:
		json.dump(results, out, ensure_ascii=False, indent=1, default=str)
	print(f"{len(results)} files. Details: {out_path}")
	return len(results)


def _flat(result, received_on):
	"""The extraction with its receipts merged, as the intake records it."""
	invoice = merge_receipts(result["receipts"], received_on)
	return {
		**{key: value for key, value in result.items() if key != "receipts"},
		**invoice,
		"bill_date": str(invoice.bill_date) if invoice.bill_date else None,
		"receipts": len(result["receipts"]),
	}


def compare(flow_model, limit=5, company=None):
	company = (
		company or frappe.defaults.get_global_default("company") or frappe.get_all("Company", pluck="name")[0]
	)
	choices = load_choices(company)
	results = []

	for row in _sample(int(limit), company):
		started = time.monotonic()
		entry = {"purchase_invoice": row.name, "file": row.file.file_name}
		try:
			read = _flat(
				extract_invoice(
					[_read_file(row.file)],
					[],
					choices,
					flow_model=flow_model,
					received_on=row.posting_date,
				),
				row.posting_date,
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
				"store": read["supplier_name"],
				"bill_no": {"read": read["bill_no"], "recorded": row.bill_no},
				"project": {"read": read["project"], "recorded": row.project},
				# Without the leader's email, only a project printed on the invoice can be read.
				"project_ok": read["project"] == row.project,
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
			f"project {'OK' if entry['project_ok'] else 'NO'} "
			f"({read['project']} vs {row.project}), {entry['seconds']}s"
		)

	done = [entry for entry in results if "error" not in entry]
	summary = {
		"flow_model": flow_model,
		"invoices": len(results),
		"errors": len(results) - len(done),
		"total_ok": sum(1 for entry in done if entry["total_ok"]),
		"date_ok": sum(1 for entry in done if entry["date_ok"]),
		"project_ok": sum(1 for entry in done if entry["project_ok"]),
	}
	print(json.dumps(summary, ensure_ascii=False))

	path = os.path.join(
		frappe.utils.get_bench_path(), "logs", f"invoice_intake_eval_{frappe.scrub(flow_model)}.json"
	)
	with open(path, "w", encoding="utf-8") as out:
		json.dump({"summary": summary, "results": results}, out, ensure_ascii=False, indent=1, default=str)
	print(f"Details: {path}")
	return summary


# Blind comparison: each case is one email (a folder of files); truth.csv holds the values
# mag read on the photos. run_cases records what a reader found without printing it, and
# score_cases compares every recorded reader with the truth.

CENT = 0.005
COHERENCE_TOLERANCE = 0.05


OCR_MODEL = "mistral-ocr-latest"


def ocr_files(files, api_key, client=None):
	"""Each file as the Markdown text Mistral OCR reads on it, pages joined."""
	from scout_manager.scout_manager.invoice_intake.extractor import _b64, get_mistral_client

	client = client or get_mistral_client(api_key)
	texts = []
	for file in files:
		data_url = f"data:{file.media_type};base64,{_b64(file.content)}"
		document = (
			{"type": "document_url", "document_url": data_url}
			if file.media_type == "application/pdf"
			else {"type": "image_url", "image_url": data_url}
		)
		response = client.ocr.process(model=OCR_MODEL, document=document)
		markdown = "\n\n".join(page.markdown for page in response.pages)
		texts.append(InvoiceFile(f"{file.file_name}.md", "text/markdown", markdown.encode("utf-8")))
	return texts


def run_cases(cases_dir, flow_model, company=None, ocr=False, params=None):
	"""Read each case folder in one call, as the mailbox would, and save the receipts found.

	With ocr, Mistral OCR reads the files first and the Flow Model gets only that text.
	`params` override the Flow Model's Extra Params, e.g. {"effort": "low"} for Claude; the
	reader is then named after them. Claude's token counts are saved with each case.
	"""
	from scout_manager.scout_manager.invoice_intake.extractor import resolve_model

	company = (
		company or frappe.defaults.get_global_default("company") or frappe.get_all("Company", pluck="name")[0]
	)
	choices = load_choices(company)
	model = resolve_model(flow_model)
	model.params = {**model.params, **(params or {})}
	results = {}
	for case in sorted(os.listdir(cases_dir)):
		folder = os.path.join(cases_dir, case)
		if not os.path.isdir(folder):
			continue
		files = []
		for file_name in sorted(os.listdir(folder)):
			extension = file_name.rsplit(".", 1)[-1].lower() if "." in file_name else ""
			if extension in MEDIA_TYPES:
				with open(os.path.join(folder, file_name), "rb") as stored:
					files.append(InvoiceFile(file_name, MEDIA_TYPES[extension], stored.read()))
		received_on = _date_from_name(files[0].file_name) if files else None
		started = time.monotonic()
		usage = []
		try:
			if ocr:
				files = ocr_files(files, model.api_key)
			read = extract_invoice(files, [], choices, model=model, received_on=received_on, usage=usage)
		except Exception as exc:
			results[case] = {"error": f"{type(exc).__name__}: {str(exc)[:300]}"}
		else:
			results[case] = {
				"received_on": str(received_on) if received_on else None,
				"seconds": round(time.monotonic() - started, 1),
				"receipts": read["receipts"],
			}
		if usage:
			results[case]["usage"] = usage
		# Values stay out of the output: the truth is written before anyone looks at them.
		print(f"{case}: {'ERROR' if 'error' in results[case] else 'read'}")

	out_dir = os.path.join(os.path.dirname(os.path.abspath(cases_dir)), "results")
	os.makedirs(out_dir, exist_ok=True)
	reader = f"{OCR_MODEL} + {flow_model}" if ocr else flow_model
	if params:
		reader += " " + " ".join(f"{key}={value}" for key, value in sorted(params.items()))
	path = os.path.join(out_dir, f"{frappe.scrub(reader)}.json")
	with open(path, "w", encoding="utf-8") as out:
		json.dump({"reader": reader, "cases": results}, out, ensure_ascii=False, indent=1, default=str)
	print(f"Saved, not shown: {path}")
	return path


def _amount(value, line, column):
	"""A typed amount, with a decimal point; empty is 0."""
	value = (value or "").strip()
	if not value:
		return 0.0
	try:
		return float(value)
	except ValueError:
		raise ValueError(f"truth.csv line {line}: {column} {value!r} is not a number like 16.64") from None


def read_truth(path):
	"""truth.csv in UTF-8: one row per receipt, amounts with a decimal point."""
	import csv

	truth = {}
	with open(path, encoding="utf-8") as stored:
		for line, row in enumerate(csv.DictReader(stored), start=2):
			case = (row.get("case") or "").strip()
			if not case or not (row.get("total") or "").strip():
				continue
			truth.setdefault(case, []).append(
				{
					"store": (row.get("store") or "").strip(),
					"date": (row.get("date") or "").strip() or None,
					"total": _amount(row["total"], line, "total"),
					"gst": _amount(row.get("gst"), line, "gst"),
					"qst": _amount(row.get("qst"), line, "qst"),
				}
			)
	return truth


def _money_equal(a, b):
	return abs(flt(a) - flt(b)) < CENT


def _coherent(receipt):
	"""Items before taxes plus the taxes make the total: what ERPNext's check needs."""
	if receipt.get("grand_total") is None:
		return False
	items = sum(flt(item.get("amount")) for item in receipt.get("items") or [])
	taxes = flt(receipt.get("gst_amount")) + flt(receipt.get("qst_amount"))
	return abs(items + taxes - flt(receipt["grand_total"])) <= COHERENCE_TOLERANCE


def score_case(truth, receipts, received_on=None):
	"""Counts for one case: each true receipt is paired with the read one closest in total."""
	unused = list(receipts)
	counts = {
		"cases": 1,
		"count_ok": int(len(receipts) == len(truth)),
		"invoice_total_ok": 0,
		"receipts": len(truth),
		"found": 0,
		"total_ok": 0,
		"gst_ok": 0,
		"qst_ok": 0,
		"dates": 0,
		"date_ok": 0,
		"coherent": 0,
		"extra": max(len(receipts) - len(truth), 0),
	}
	for expected in truth:
		candidates = [r for r in unused if r.get("grand_total") is not None]
		if not candidates:
			continue
		read = min(candidates, key=lambda r: abs(flt(r["grand_total"]) - expected["total"]))
		unused.remove(read)
		counts["found"] += 1
		counts["total_ok"] += _money_equal(read["grand_total"], expected["total"])
		counts["gst_ok"] += _money_equal(read.get("gst_amount"), expected["gst"])
		counts["qst_ok"] += _money_equal(read.get("qst_amount"), expected["qst"])
		counts["coherent"] += _coherent(read)
		if expected["date"]:
			counts["dates"] += 1
			# The date the intake records: an ambiguous one is read in the plausible order.
			recorded = plausible_bill_date(_safe_date(read.get("bill_date")), received_on)
			counts["date_ok"] += bool(_same_date(recorded, expected["date"]))
	invoice = merge_receipts(receipts, received_on)
	counts["invoice_total_ok"] = int(
		invoice.grand_total is not None
		and _money_equal(invoice.grand_total, sum(expected["total"] for expected in truth))
	)
	return counts


def score_cases(eval_dir):
	"""Compare every reader in results/ with truth.csv and print one line per reader."""
	truth = read_truth(os.path.join(eval_dir, "truth.csv"))
	results_dir = os.path.join(eval_dir, "results")
	report = {}
	for name in sorted(os.listdir(results_dir)):
		if not name.endswith(".json"):
			continue
		with open(os.path.join(results_dir, name), encoding="utf-8") as stored:
			recorded = json.load(stored)
		totals, errors, missing = {}, 0, []
		for case, expected in truth.items():
			read = recorded["cases"].get(case)
			if not read:
				missing.append(case)
				continue
			if "error" in read:
				errors += 1
				read = {"receipts": []}
			for key, value in score_case(expected, read["receipts"], read.get("received_on")).items():
				totals[key] = totals.get(key, 0) + value
		report[recorded["reader"]] = {**totals, "errors": errors, "missing": missing}
		t = totals
		print(
			f"{recorded['reader']}: factures justes {t.get('invoice_total_ok', 0)}/{t.get('cases', 0)}, "
			f"nombre de reçus {t.get('count_ok', 0)}/{t.get('cases', 0)}, "
			f"reçus trouvés {t.get('found', 0)}/{t.get('receipts', 0)} (+{t.get('extra', 0)} en trop), "
			f"totaux {t.get('total_ok', 0)}, TPS {t.get('gst_ok', 0)}, TVQ {t.get('qst_ok', 0)}, "
			f"dates {t.get('date_ok', 0)}/{t.get('dates', 0)}, articles cohérents {t.get('coherent', 0)}, "
			f"erreurs {errors}" + (f", cas absents {', '.join(missing)}" if missing else "")
		)
	return report
