import csv
import unittest
from copy import deepcopy
from io import StringIO

from modules.member_audit import audit_members, export_member_findings_csv


class MemberAuditTests(unittest.TestCase):
    def test_healthy_roster_without_tasks(self):
        members = [
            {"id": 1, "name": "Ada", "role": "Lead", "email": "ada@example.org"},
            {"id": 2, "name": "Lin", "role": "Contributor", "email": ""},
            {"id": 3, "name": "Sam", "role": " Contributor ", "email": " \t"},
            {"id": 4, "role": "Contributor", "is_active": 0},
        ]

        report = audit_members(members)

        self.assertTrue(report["ok"])
        self.assertEqual(report["findings"], [])
        self.assertEqual(report["error_count"], 0)
        self.assertEqual(report["active_count"], 3)
        self.assertEqual(report["inactive_count"], 1)
        self.assertEqual(report["role_counts"], {"Lead": 1, "Contributor": 3})
        self.assertEqual(report["open_tasks_by_member"], {})

    def test_duplicate_email_is_trimmed_and_case_insensitive(self):
        members = [
            {"id": 1, "name": "Ada", "role": "Lead", "email": " ADA@example.org "},
            {"id": 2, "email": "ada@EXAMPLE.ORG", "is_active": 0},
        ]

        report = audit_members(members)

        self.assertFalse(report["ok"])
        self.assertEqual(report["error_count"], 2)
        self.assertEqual(
            [(f["code"], f["severity"], f["member_id"]) for f in report["findings"]],
            [("DUPLICATE_EMAIL", "error", 1), ("DUPLICATE_EMAIL", "error", 2)],
        )

    def test_invalid_email_and_missing_active_profile_fields_are_warnings(self):
        members = [
            {"id": 1, "name": " \t", "role": "Lead", "email": "ada.example.org"},
            {"id": 2, "name": "Lin", "role": None, "email": "lin.dev@localhost"},
            {"id": 3, "is_active": 0, "email": ""},
        ]

        report = audit_members(members)

        self.assertTrue(report["ok"])
        self.assertCountEqual(
            [(f["code"], f["severity"], f["member_id"]) for f in report["findings"]],
            [
                ("INVALID_EMAIL", "warning", 1),
                ("INVALID_EMAIL", "warning", 2),
                ("MISSING_PROFILE_FIELD", "warning", 1),
                ("MISSING_PROFILE_FIELD", "warning", 2),
            ],
        )
        self.assertEqual(report["role_counts"], {"Lead": 1})

    def test_open_task_rollup_and_ownership_warnings(self):
        members = [
            {"id": 1, "name": "Ada", "role": "Lead", "is_active": 1},
            {"id": 2, "is_active": 0},
            {"id": 3, "is_active": 1, "deleted_at": "2026-01-01"},
            {"id": 4, "is_active": 0},
        ]
        tasks = [
            {"owner_id": 1, "status": "in progress"},
            {"owner_id": 2, "status": "pending"},
            {"owner_id": 2, "status": "blocked"},
            {"owner_id": 2, "status": "已完成"},
            {"owner_id": 3, "status": "pending"},
            {"owner_id": 3, "status": "done"},
            {"owner_id": 4, "status": "cancelled"},
            {"id": 9, "owner_id": 99, "status": "pending"},
            {"owner_id": 100, "status": "已取消"},
            {"owner_id": None, "status": "pending"},
            {"status": "pending"},
        ]
        original_inputs = deepcopy((members, tasks))

        report = audit_members(members, tasks)

        self.assertTrue(report["ok"])
        self.assertEqual(report["active_count"], 1)
        self.assertEqual(report["inactive_count"], 3)
        self.assertEqual(report["open_tasks_by_member"], {1: 1, 2: 2, 3: 1})
        self.assertCountEqual(
            [(f["code"], f["severity"], f["member_id"]) for f in report["findings"]],
            [
                ("INACTIVE_WITH_OPEN_TASKS", "warning", 2),
                ("INACTIVE_WITH_OPEN_TASKS", "warning", 3),
                ("UNKNOWN_OWNER_TASK", "warning", 99),
            ],
        )
        self.assertEqual((members, tasks), original_inputs)

    def test_csv_neutralizes_formula_prefixes_and_preserves_csv_quoting(self):
        findings = [
            {"code": "=1+1", "severity": "+warning", "member_id": "-7",
             "message": " \t@user, first line\nsecond line"},
            {"code": "INVALID_EMAIL", "severity": "warning", "member_id": -7,
             "message": 'Quoted "text", with punctuation'},
        ]

        rows = list(csv.reader(StringIO(export_member_findings_csv(findings))))

        self.assertEqual(rows, [
            ["code", "severity", "member_id", "message"],
            ["'=1+1", "'+warning", "'-7", "' \t@user, first line\nsecond line"],
            ["INVALID_EMAIL", "warning", "-7", 'Quoted "text", with punctuation'],
        ])
