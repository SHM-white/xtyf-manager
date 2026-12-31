"""Read-only reconciliation of BOM prices, quantities, and stock."""

import csv
import io
import re
from collections import Counter

from modules.csv_security import safe_csv_cell
from modules.money import format_cents, to_cents


_INTEGER = re.compile(r"[+-]?[0-9]+")
_CSV_FIELDS = ("code", "severity", "sku", "message")


def _normalize_sku(value):
    return "" if value is None else str(value).strip().upper()


def _price_cents(item, field):
    amount = item.get(field)
    amount_cents = None if amount is None else to_cents(amount)
    cents = item.get(f"{field}_cents")
    if cents is None:
        return amount_cents
    if isinstance(cents, str) and _INTEGER.fullmatch(cents.strip()):
        cents = int(cents)
    if type(cents) is not int or cents < 0:
        raise ValueError("Price in cents must be a non-negative integer")
    return cents


def audit_bom(items, *, inventory_by_sku=None):
    """Audit BOM rows against optional on-hand quantities keyed by SKU.

    Cent fields take precedence over decimal amounts. Calculated line totals
    take precedence over reported totals, which can supply a total when the
    unit price is omitted. An unlisted SKU has zero available stock.
    """
    findings = []
    shortages = []
    sku_counts = Counter()
    required_by_sku = Counter()
    total_cents = 0

    def add_finding(code, severity, sku, message):
        findings.append({"code": code, "severity": severity, "sku": sku, "message": message})

    for item in items:
        sku = _normalize_sku(item.get("sku"))
        sku_counts[sku] += 1
        if sku_counts[sku] == 2:
            add_finding("DUPLICATE_SKU", "warning", sku, "SKU appears on multiple BOM rows.")

        supplier = item.get("supplier")
        if supplier is None or not str(supplier).strip():
            add_finding("MISSING_SUPPLIER", "warning", sku, "Supplier is blank.")

        quantity = item.get("quantity")
        valid_quantity = type(quantity) is int and quantity > 0
        if not valid_quantity:
            add_finding("INVALID_QUANTITY", "error", sku, "Quantity must be a positive integer.")

        prices = {}
        for field, label in (("unit_price", "Unit price"), ("extended_price", "Extended price")):
            try:
                prices[field] = _price_cents(item, field)
            except ValueError:
                add_finding("INVALID_PRICE", "error", sku, f"{label} must be a valid non-negative price.")

        if not valid_quantity:
            continue
        required_by_sku[sku] += quantity

        unit_cents = prices.get("unit_price")
        extended_cents = prices.get("extended_price")
        if unit_cents is not None:
            expected_cents = quantity * unit_cents
            total_cents += expected_cents
            if extended_cents is not None and extended_cents != expected_cents:
                add_finding(
                    "EXTENDED_TOTAL_MISMATCH", "error", sku,
                    f"Extended price {format_cents(extended_cents)} differs from "
                    f"the calculated line total {format_cents(expected_cents)}.",
                )
        elif "unit_price" in prices and extended_cents is not None:
            total_cents += extended_cents

    if inventory_by_sku is not None:
        stock_by_sku = {_normalize_sku(sku): available for sku, available in inventory_by_sku.items()}
        for sku, required_qty in required_by_sku.items():
            available = stock_by_sku.get(sku, 0)
            if available < required_qty:
                shortages.append({
                    "sku": sku,
                    "required_qty": required_qty,
                    "available": available,
                    "shortage_qty": required_qty - available,
                })
                add_finding(
                    "STOCK_SHORTAGE", "warning", sku,
                    f"Required quantity is {required_qty}, with {available} available.",
                )

    error_count = sum(finding["severity"] == "error" for finding in findings)
    return {
        "findings": findings,
        "total_cents": total_cents,
        "total_amount": format_cents(total_cents),
        "total_quantity": sum(required_by_sku.values()),
        "shortages": shortages,
        "error_count": error_count,
        "ok": error_count == 0,
    }


def export_bom_findings_csv(findings) -> str:
    """Export findings with spreadsheet-safe cells in a fixed column order."""
    output = io.StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow(_CSV_FIELDS)
    for finding in findings:
        writer.writerow(safe_csv_cell(finding[field]) for field in _CSV_FIELDS)
    return output.getvalue()
