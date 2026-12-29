"""Read-only consistency checks for funds records and their ledger projection."""

import csv
import sqlite3
from contextlib import closing
from datetime import date
from io import StringIO

from modules import funds_ledger
from modules.csv_security import safe_csv_cell
from modules.money import format_cents, to_cents


def _normalize(value):
    return "" if value is None else str(value).strip().casefold()


def _record_cents(record):
    amount = to_cents(record["amount"]) if "amount" in record else None
    if "amount_cents" not in record and amount is not None:
        return amount, False

    raw_cents = record.get("amount_cents")
    cents = int(raw_cents)
    if (
        isinstance(raw_cents, bool)
        or cents < 0
        or (not isinstance(raw_cents, str) and raw_cents != cents)
    ):
        raise ValueError("amount_cents must be a non-negative integer")
    return cents, amount is not None and amount != cents


def _format_summary(summary, balance_key):
    summary[f"{balance_key}_cents"] = summary["income_cents"] - summary["expense_cents"]
    for key in ("income", "expense", balance_key):
        summary[key] = format_cents(summary[f"{key}_cents"])


def audit_records(records, *, reference_date=None, aging_days=30):
    """Audit records and summarize valid amounts, with monthly totals by valid date."""
    today = date.today() if reference_date is None else reference_date
    findings = []
    totals = {"income_cents": 0, "expense_cents": 0}
    monthly_summary = {}
    seen = set()

    def add_finding(code, severity, record_id, message):
        findings.append(
            {"code": code, "severity": severity, "record_id": record_id, "message": message}
        )

    for record in records:
        record_id = record.get("id", record.get("record_id"))
        record_type = record.get("record_type")
        raw_date = record.get("record_date")
        try:
            record_date = date.fromisoformat(raw_date)
            if record_date.isoformat() != raw_date:
                raise ValueError
        except (TypeError, ValueError):
            record_date = None
            add_finding("INVALID_DATE", "error", record_id, "Expected a YYYY-MM-DD record_date.")

        try:
            cents, mismatch = _record_cents(record)
        except (TypeError, ValueError, OverflowError):
            cents = None
            add_finding("INVALID_AMOUNT", "error", record_id, "Expected a non-negative amount.")
        else:
            if mismatch:
                add_finding("AMOUNT_MISMATCH", "error", record_id, "amount and amount_cents differ.")

        source_dest = _normalize(record.get("source_dest"))
        applicant = _normalize(record.get("applicant"))
        if record_type == "出":
            fields = (
                ("source_dest", source_dest),
                ("applicant", applicant),
                ("handler", _normalize(record.get("handler"))),
            )
            missing = [field for field, value in fields if not value]
            if missing:
                add_finding(
                    "MISSING_EXPENSE_FIELDS", "warning", record_id,
                    f"Missing expense fields: {', '.join(missing)}.",
                )

        if cents is not None and record_date is not None:
            key = (record_type, cents, record_date, source_dest, applicant)
            if key in seen:
                add_finding("POSSIBLE_DUPLICATE", "warning", record_id, "Matches an earlier record.")
            seen.add(key)

        if (
            record_type == "出"
            and record_date is not None
            and record.get("review_status", "") in ("待审核", "pending", "")
            and (today - record_date).days > aging_days
        ):
            add_finding("STALE_UNAPPROVED", "warning", record_id, "Expense is overdue for review.")

        if cents is None or record_type not in ("入", "出"):
            continue
        amount_key = "income_cents" if record_type == "入" else "expense_cents"
        totals[amount_key] += cents
        if record_date is not None:
            month = monthly_summary.setdefault(
                raw_date[:7], {"income_cents": 0, "expense_cents": 0, "count": 0}
            )
            month[amount_key] += cents
            month["count"] += 1

    _format_summary(totals, "balance")
    for month in monthly_summary.values():
        _format_summary(month, "net")
    error_count = sum(finding["severity"] == "error" for finding in findings)
    return {
        "total_records": len(records),
        "error_count": error_count,
        "warning_count": len(findings) - error_count,
        "ok": error_count == 0,
        "totals": totals,
        "monthly_summary": monthly_summary,
        "findings": findings,
    }


def audit_ledger_state(conn):
    """Check projection status without changing the caller's connection settings."""
    with closing(conn.cursor()) as cursor:
        cursor.row_factory = sqlite3.Row
        status = funds_ledger.status(cursor)
    lag = status["revision"] - status["synced_revision"]
    return {
        "synced": lag == 0 and status["state"] == "ok",
        "lag_revisions": max(0, lag),
        "state": status["state"],
        "last_error": status["last_error"],
    }


def export_findings_csv(findings) -> str:
    """Export findings as CSV with spreadsheet-safe cells."""
    columns = ("code", "severity", "record_id", "message")
    output = StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow(safe_csv_cell(column) for column in columns)
    for finding in findings:
        writer.writerow(safe_csv_cell(finding[column]) for column in columns)
    return output.getvalue()
