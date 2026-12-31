import csv
import io
import unittest
from copy import deepcopy

from modules.asset_bom_audit import audit_bom, export_bom_findings_csv


class AssetBomAuditTests(unittest.TestCase):
    def test_healthy_bom_reconciles_without_modifying_inputs(self):
        items = [
            {"sku": " bolt-1 ", "name": "Bolt", "quantity": 3, "unit_price": "1.275",
             "extended_price": "3.84", "supplier": "Fasteners Ltd"},
            {"sku": "NUT-1", "name": "Nut", "quantity": 2, "unit_price_cents": "35",
             "extended_price_cents": 70, "supplier": "Fasteners Ltd"},
        ]
        inventory = {"Bolt-1": 3, " nut-1 ": 4}
        original_items = deepcopy(items)
        original_inventory = inventory.copy()

        result = audit_bom(iter(items), inventory_by_sku=inventory)

        self.assertTrue(result["ok"])
        self.assertEqual(result["error_count"], 0)
        self.assertEqual(result["findings"], [])
        self.assertEqual(result["shortages"], [])
        self.assertEqual(result["total_quantity"], 5)
        self.assertEqual(result["total_cents"], 454)
        self.assertEqual(result["total_amount"], "4.54")
        self.assertEqual(items, original_items)
        self.assertEqual(inventory, original_inventory)

    def test_all_finding_codes_and_severities(self):
        items = [
            {"sku": "part", "name": "Part", "quantity": 3, "unit_price_cents": 200,
             "extended_price_cents": 601, "supplier": "Supplier"},
            {"sku": " PART ", "name": "Part", "quantity": True, "unit_price": "-0.001",
             "extended_price": "malformed", "supplier": "  "},
        ]

        result = audit_bom(items, inventory_by_sku={})

        self.assertCountEqual(
            [(finding["code"], finding["severity"], finding["sku"]) for finding in result["findings"]],
            [
                ("INVALID_QUANTITY", "error", "PART"),
                ("INVALID_PRICE", "error", "PART"),
                ("INVALID_PRICE", "error", "PART"),
                ("EXTENDED_TOTAL_MISMATCH", "error", "PART"),
                ("DUPLICATE_SKU", "warning", "PART"),
                ("STOCK_SHORTAGE", "warning", "PART"),
                ("MISSING_SUPPLIER", "warning", "PART"),
            ],
        )
        self.assertFalse(result["ok"])
        self.assertEqual(result["error_count"], 4)
        self.assertEqual(result["total_quantity"], 3)
        self.assertEqual(result["total_cents"], 600)
        self.assertEqual(result["shortages"][0]["available"], 0)

    def test_invalid_quantity_and_cent_types(self):
        item = {"sku": "PART", "name": "Part", "quantity": 1, "supplier": "Supplier"}
        for quantity in (0, -1, 1.0, 1.5, "2", False, None):
            with self.subTest(quantity=quantity):
                result = audit_bom([{**item, "quantity": quantity}])
                self.assertEqual([f["code"] for f in result["findings"]], ["INVALID_QUANTITY"])
                self.assertEqual(result["total_quantity"], 0)

        for cents in (-1, True, 1.5, "1.5", "NaN", ""):
            with self.subTest(cents=cents):
                result = audit_bom([{**item, "extended_price_cents": cents}])
                self.assertEqual([f["code"] for f in result["findings"]], ["INVALID_PRICE"])

    def test_stock_shortage_aggregates_normalized_duplicate_skus(self):
        items = [
            {"sku": sku, "name": "Washer", "quantity": quantity, "supplier": "Supplier"}
            for sku, quantity in (("washer", 3), (" WASHER ", 4), ("Washer", 2))
        ]

        result = audit_bom(items, inventory_by_sku={" Washer ": 5})

        self.assertTrue(result["ok"])
        self.assertEqual(result["total_quantity"], 9)
        self.assertEqual(result["shortages"], [
            {"sku": "WASHER", "required_qty": 9, "available": 5, "shortage_qty": 4},
        ])
        self.assertCountEqual(
            [finding["code"] for finding in result["findings"]],
            ["DUPLICATE_SKU", "STOCK_SHORTAGE"],
        )
        self.assertEqual(audit_bom(items)["shortages"], [])

    def test_cent_totals_exceed_float_precision(self):
        items = [
            {"sku": "LARGE", "name": "Large", "quantity": 2, "supplier": "Supplier",
             "unit_price": "92233720368547758.07", "extended_price_cents": "18446744073709551614"},
            {"sku": "SMALL", "name": "Small", "quantity": 1, "supplier": "Supplier",
             "extended_price_cents": 1},
        ]

        result = audit_bom(items)

        self.assertTrue(result["ok"])
        self.assertEqual(result["total_cents"], 18_446_744_073_709_551_615)
        self.assertIs(type(result["total_cents"]), int)
        self.assertEqual(result["total_amount"], "184467440737095516.15")

    def test_csv_neutralizes_formulas_in_every_field(self):
        findings = [
            {"code": "=1+1", "severity": "+1", "sku": " -1", "message": '@SUM(1, "2")'},
            {"code": "MISSING_SUPPLIER", "severity": "warning", "sku": "\tPART", "message": "Blank"},
        ]

        rows = list(csv.reader(io.StringIO(export_bom_findings_csv(findings), newline="")))

        self.assertEqual(rows, [
            ["code", "severity", "sku", "message"],
            ["'=1+1", "'+1", "' -1", "'@SUM(1, \"2\")"],
            ["MISSING_SUPPLIER", "warning", "'\tPART", "Blank"],
        ])


if __name__ == "__main__":
    unittest.main()
