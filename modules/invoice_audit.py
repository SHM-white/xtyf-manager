"""Read-only reconciliation of invoice catalog records and their filenames."""

import csv
import io
import ntpath
import posixpath
import re

from modules.csv_security import safe_csv_cell
from modules.money import format_cents, to_cents


# Importing modules.invoices runs catalog maintenance. Mirror its filename
# pattern and amount hints here so the audit can work on records alone.
_INVOICE_NAME = re.compile(
    r"(?:\d+-)?.+?-(?P<amount>[\d,.]+)元-(?P<vendor>.+?)(?:-\d{10,30})?"
    r"-(?P<date>\d{4}\.\d{2}\.\d{2})-发票"
)
_AMOUNT_HINT = re.compile(r"(?P<amount>[\d,.]+)元")
_FORMATTED_AMOUNT = re.compile(r"(?:[0-9]+|[0-9]{1,3}(?:,[0-9]{3})+)(?:\.[0-9]*)?|\.[0-9]+")
_CSV_FIELDS = ("code", "severity", "filename", "message")


def _filename_details(filename):
    if not filename.lower().endswith(".pdf"):
        return None, "", ""
    stem = filename[:-4]
    structured = _INVOICE_NAME.fullmatch(stem)
    match = structured or _AMOUNT_HINT.search(stem)
    if not match or not _FORMATTED_AMOUNT.fullmatch(match["amount"]):
        return None, "", ""
    try:
        cents = to_cents(match["amount"].replace(",", ""))
    except ValueError:
        return None, "", ""
    if structured:
        return cents, structured["date"].replace(".", "-"), structured["vendor"]
    return cents, "", ""


def _explicit_cents(entry):
    cents = entry.get("amount_cents")
    if cents is not None:
        if isinstance(cents, str):
            cents = int(cents)
        if type(cents) is not int:
            raise ValueError("amount_cents must be an integer")
        return cents
    amount = entry.get("amount")
    return to_cents(amount) if amount is not None else None


def _finding(code, severity, filename, message):
    return {"code": code, "severity": severity, "filename": filename, "message": message}


def audit_invoice_catalog(entries, *, ledger_amounts_cents=None):
    """Audit supplied records and total every entry in integer cents.

    Amounts use amount_cents, amount, a filename hint, then zero, in that order.
    Rollups use trimmed labels and the empty string for missing labels.
    Duplicate warnings identify each repeat after the first occurrence.
    """
    findings = []
    seen_paths = set()
    seen_invoices = set()
    by_category = {}
    by_status = {}
    total_cents = count = 0

    for count, entry in enumerate(entries, 1):
        filename = entry["filename"]
        path = filename.replace("\\", "/")
        normalized_path = posixpath.normpath(path)
        parts = path.split("/")
        if (path.startswith("/") or ntpath.splitdrive(path)[0]
                or ntpath.splitdrive(normalized_path)[0] or ".." in parts or "\x00" in path):
            findings.append(_finding("UNSAFE_PATH", "error", filename, "Expected a safe relative path."))
        if entry.get("size_bytes") == 0:
            findings.append(_finding("EMPTY_FILE", "error", filename, "Invoice file is empty."))

        filename_cents, date, vendor = _filename_details(parts[-1])
        if not date:
            findings.append(_finding("UNPARSEABLE_FILENAME", "warning", filename,
                                     "Filename does not match the structured invoice pattern."))
        explicit_cents = _explicit_cents(entry)
        if filename_cents is not None and explicit_cents is not None and filename_cents != explicit_cents:
            findings.append(_finding("AMOUNT_MISMATCH", "error", filename,
                                     f"Filename amount {format_cents(filename_cents)} differs from "
                                     f"catalog amount {format_cents(explicit_cents)}."))
        cents = explicit_cents if explicit_cents is not None else (filename_cents or 0)

        path_key = normalized_path.casefold()
        duplicate = path_key in seen_paths
        seen_paths.add(path_key)
        vendor_key = "".join(vendor.split()).casefold()
        if date and vendor_key:
            invoice_key = (cents, date, vendor_key)
            duplicate = duplicate or invoice_key in seen_invoices
            seen_invoices.add(invoice_key)
        if duplicate:
            findings.append(_finding("DUPLICATE_INVOICE", "warning", filename,
                                     "An earlier entry has the same filename or invoice details."))

        category = (entry.get("category") or "").strip()
        status = (entry.get("status") or "").strip()
        if not category:
            findings.append(_finding("MISSING_CATEGORY", "warning", filename, "Catalog category is blank."))
        total_cents += cents
        by_category[category] = by_category.get(category, 0) + cents
        by_status[status] = by_status.get(status, 0) + cents

    error_count = sum(finding["severity"] == "error" for finding in findings)
    return {
        "ok": error_count == 0,
        "count": count,
        "error_count": error_count,
        "warning_count": len(findings) - error_count,
        "total_cents": total_cents,
        "total_amount": format_cents(total_cents),
        "ledger_diff_cents": total_cents - sum(ledger_amounts_cents) if ledger_amounts_cents is not None else None,
        "by_category": by_category,
        "by_status": by_status,
        "findings": findings,
    }


def export_invoice_findings_csv(findings) -> str:
    output = io.StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow(_CSV_FIELDS)
    for finding in findings:
        writer.writerow(safe_csv_cell(finding[field]) for field in _CSV_FIELDS)
    return output.getvalue()
