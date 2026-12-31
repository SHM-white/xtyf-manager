import csv
import io
import unittest

from modules.invoice_audit import audit_invoice_catalog, export_invoice_findings_csv


class InvoiceAuditTests(unittest.TestCase):
    def test_healthy_catalog_reconciles_with_exact_cent_rollups(self):
        entries = [
            {"filename": r"2026.07\01-Travel-0.105元-Acme-123456789012-2026.07.03-发票.PDF",
             "size_bytes": 10, "amount": "0.105", "category": " Travel ", "status": "pending"},
            {"filename": "2026.07/Travel-0.20元-Rail-2026.07.04-发票.pdf",
             "amount_cents": "20", "category": "Travel", "status": "paid"},
            {"filename": "Office-1,234.56元-Stationery-2026.07.05-发票.pdf",
             "category": "Office", "status": "pending"},
        ]

        report = audit_invoice_catalog(iter(entries), ledger_amounts_cents=[11, 20, 123456])

        self.assertEqual(report, {
            "ok": True,
            "count": 3,
            "error_count": 0,
            "warning_count": 0,
            "total_cents": 123487,
            "total_amount": "1234.87",
            "ledger_diff_cents": 0,
            "by_category": {"Travel": 31, "Office": 123456},
            "by_status": {"pending": 123467, "paid": 20},
            "findings": [],
        })

    def test_empty_unstructured_invoice_with_blank_category(self):
        filename = "../receipt.pdf"
        report = audit_invoice_catalog([{"filename": filename, "size_bytes": 0, "category": "  "}])

        self.assertFalse(report["ok"])
        self.assertEqual(report["error_count"], 2)
        self.assertEqual(report["warning_count"], 2)
        self.assertIsNone(report["ledger_diff_cents"])
        self.assertEqual(report["by_category"], {"": 0})
        self.assertEqual(report["by_status"], {"": 0})
        self.assertCountEqual([(item["code"], item["severity"]) for item in report["findings"]], [
            ("UNSAFE_PATH", "error"), ("EMPTY_FILE", "error"),
            ("UNPARSEABLE_FILENAME", "warning"), ("MISSING_CATEGORY", "warning"),
        ])
        for finding in report["findings"]:
            self.assertEqual(finding["filename"], filename)
            self.assertTrue(finding["message"])

    def test_amount_mismatch_keeps_explicit_zero_for_reconciliation(self):
        entry = {"filename": "Travel-0.02元-Acme-2026.07.03-发票.pdf",
                 "amount_cents": 0, "category": "Travel"}
        report = audit_invoice_catalog([entry], ledger_amounts_cents=[2])

        self.assertFalse(report["ok"])
        self.assertEqual(report["total_cents"], 0)
        self.assertEqual(report["ledger_diff_cents"], -2)
        self.assertEqual([(item["code"], item["severity"]) for item in report["findings"]],
                         [("AMOUNT_MISMATCH", "error")])

    def test_duplicates_by_invoice_details_or_normalized_path(self):
        same_invoice = "archive/Office-1.00元-ACME CO-2026.07.03-发票.pdf"
        same_path = "receipts/./MISC.PDF"
        entries = [{"filename": filename, "category": "Office"} for filename in (
            "Office-1元-Acme  Co-2026.07.03-发票.pdf", same_invoice,
            r"Receipts\misc.pdf", same_path,
        )]
        report = audit_invoice_catalog(entries, ledger_amounts_cents=[])

        self.assertTrue(report["ok"])
        self.assertEqual(report["ledger_diff_cents"], 200)
        self.assertEqual([(item["filename"], item["severity"]) for item in report["findings"]
                          if item["code"] == "DUPLICATE_INVOICE"],
                         [(same_invoice, "warning"), (same_path, "warning")])

    def test_unsafe_paths_are_detected_on_every_platform(self):
        for filename in ("/receipt.pdf", r"\receipt.pdf", r"C:\receipt.pdf", "C:receipt.pdf",
                         r"\\server\share\receipt.pdf", r"folder\..\receipt.pdf", "bad\x00name.pdf"):
            with self.subTest(filename=filename):
                report = audit_invoice_catalog([{"filename": filename, "category": "Travel"}])
                self.assertEqual([item["filename"] for item in report["findings"]
                                  if item["code"] == "UNSAFE_PATH"], [filename])

    def test_unstructured_filename_amount_is_still_a_hint(self):
        report = audit_invoice_catalog([{"filename": "receipt-5.25元.pdf", "category": "Travel"}])

        self.assertEqual(report["total_cents"], 525)
        self.assertEqual([item["code"] for item in report["findings"]], ["UNPARSEABLE_FILENAME"])

    def test_csv_neutralizes_formulas_in_every_column(self):
        findings = [{"code": "=1+1", "severity": " +2", "filename": "\t@receipt.pdf",
                     "message": "-1,\nnext line"}]

        exported = export_invoice_findings_csv(findings)

        self.assertEqual(list(csv.reader(io.StringIO(exported, newline=""))), [
            ["code", "severity", "filename", "message"],
            ["'=1+1", "' +2", "'\t@receipt.pdf", "'-1,\nnext line"],
        ])
