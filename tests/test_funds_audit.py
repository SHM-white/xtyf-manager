import csv
import sqlite3
import unittest
from datetime import date
from io import StringIO

from modules import funds_ledger
from modules.funds_audit import audit_ledger_state, audit_records, export_findings_csv


class FundsAuditTests(unittest.TestCase):
    def test_balanced_ledger_and_monthly_totals(self):
        expense = {
            "record_type": "出",
            "source_dest": "Supplies",
            "applicant": "Alice",
            "handler": "Bob",
            "review_status": "pending",
        }
        records = [
            {"id": 1, "record_type": "入", "record_date": "2025-01-01",
             "amount": "0.10", "amount_cents": 10},
            {"id": 2, "record_type": "入", "record_date": "2025-01-02", "amount": "0.195"},
            dict(expense, id=3, record_date="2025-01-31", amount_cents="10"),
            dict(expense, id=4, record_date="2025-02-01", amount_cents=20),
        ]

        result = audit_records(records, reference_date=date(2025, 3, 2))

        self.assertTrue(result["ok"])
        self.assertEqual(result["total_records"], 4)
        self.assertEqual(result["error_count"], 0)
        self.assertEqual(result["warning_count"], 0)
        self.assertEqual(result["findings"], [])
        self.assertEqual(result["totals"], {
            "income_cents": 30, "expense_cents": 30, "balance_cents": 0,
            "income": "0.30", "expense": "0.30", "balance": "0.00",
        })
        self.assertEqual(result["monthly_summary"], {
            "2025-01": {
                "income_cents": 30, "expense_cents": 10, "net_cents": 20,
                "income": "0.30", "expense": "0.10", "net": "0.20", "count": 3,
            },
            "2025-02": {
                "income_cents": 0, "expense_cents": 20, "net_cents": -20,
                "income": "0.00", "expense": "0.20", "net": "-0.20", "count": 1,
            },
        })

    def test_findings_identify_the_affected_records(self):
        expense = {
            "record_type": "出",
            "record_date": "2025-03-01",
            "amount_cents": 50,
            "source_dest": " Supplies ",
            "applicant": " Alice ",
            "handler": "Bob",
            "review_status": "待审核",
        }
        records = [
            {"id": 1, "record_type": "入", "record_date": "20250101", "amount": "1"},
            {"id": 2, "record_type": "入", "record_date": "2025-01-01", "amount_cents": -1},
            {"id": 3, "record_type": "入", "record_date": "2025-01-01",
             "amount": "1.23", "amount_cents": 124},
            dict(expense, id=4, record_date="2025-01-01", handler=" \t"),
            dict(expense, id=5),
            dict(expense, id=6, source_dest="supplies", applicant="ALICE"),
        ]

        result = audit_records(records, reference_date=date(2025, 3, 2))

        self.assertFalse(result["ok"])
        self.assertEqual(result["error_count"], 3)
        self.assertEqual(result["warning_count"], 3)
        self.assertCountEqual(
            [(item["code"], item["severity"], item["record_id"]) for item in result["findings"]],
            [
                ("INVALID_DATE", "error", 1),
                ("INVALID_AMOUNT", "error", 2),
                ("AMOUNT_MISMATCH", "error", 3),
                ("MISSING_EXPENSE_FIELDS", "warning", 4),
                ("STALE_UNAPPROVED", "warning", 4),
                ("POSSIBLE_DUPLICATE", "warning", 6),
            ],
        )
        self.assertTrue(all(item["message"] for item in result["findings"]))
        self.assertEqual(result["totals"]["income_cents"], 224)
        self.assertEqual(result["monthly_summary"]["2025-01"]["income_cents"], 124)

    def test_invalid_amount_values(self):
        for fields in ({}, {"amount": "abc"}, {"amount": "-0.001"},
                       {"amount_cents": 1.5}, {"amount_cents": True}):
            with self.subTest(fields=fields):
                record = {"record_type": "入", "record_date": "2025-01-01", **fields}
                result = audit_records([record])
                self.assertEqual([item["code"] for item in result["findings"]], ["INVALID_AMOUNT"])
                self.assertEqual(result["totals"]["income_cents"], 0)

    def test_ledger_projection_status(self):
        conn = sqlite3.connect(":memory:")
        self.addCleanup(conn.close)
        conn.execute("CREATE TABLE records (id INTEGER PRIMARY KEY)")
        funds_ledger.migrate(conn)
        funds_ledger.synced(conn, 0)
        self.assertEqual(audit_ledger_state(conn), {
            "synced": True, "lag_revisions": 0, "state": "ok", "last_error": "",
        })

        conn.execute("INSERT INTO records DEFAULT VALUES")
        self.assertEqual(audit_ledger_state(conn), {
            "synced": False, "lag_revisions": 1, "state": "pending", "last_error": "",
        })

        funds_ledger.failed(conn, RuntimeError())
        self.assertEqual(audit_ledger_state(conn), {
            "synced": False, "lag_revisions": 1, "state": "failed", "last_error": "RuntimeError",
        })
        self.assertIsNone(conn.row_factory)

    def test_csv_neutralizes_formula_prefixes_in_each_column(self):
        formula = "=CMD|' /C calc'!A0"
        findings = [
            {"code": formula, "severity": "\tfoo", "record_id": "+1", "message": "@费用,凭证"},
            {"code": "INVALID_DATE", "severity": "error", "record_id": 7, "message": "日期无效"},
        ]

        rows = list(csv.reader(StringIO(export_findings_csv(findings))))

        self.assertEqual(rows, [
            ["code", "severity", "record_id", "message"],
            ["'" + formula, "'\tfoo", "'+1", "'@费用,凭证"],
            ["INVALID_DATE", "error", "7", "日期无效"],
        ])
