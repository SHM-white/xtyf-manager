import csv
import sqlite3
import unittest
from datetime import date
from io import StringIO

from modules.task_graph_audit import audit_task_graph, export_graph_findings_csv


class TaskGraphAuditTests(unittest.TestCase):
    def setUp(self):
        self.conn = sqlite3.connect(":memory:")
        self.addCleanup(self.conn.close)
        self.conn.executescript(
            """
            CREATE TABLE tasks (
                id INTEGER PRIMARY KEY,
                parent_id INTEGER,
                start_date TEXT,
                due_date TEXT,
                status TEXT,
                owner TEXT,
                deleted_at TEXT
            );
            CREATE TABLE task_dependencies (task_id INTEGER, predecessor_id INTEGER);
            """
        )

    def test_clean_diamond_graph_has_a_deterministic_critical_path(self):
        self.conn.executemany(
            "INSERT INTO tasks (id) VALUES (?)", [(4,), (2,), (6,), (1,), (3,), (5,)]
        )
        edges = [(4, 3), (5, 4), (3, 1), (4, 2), (2, 1)]
        self.conn.executemany("INSERT INTO task_dependencies VALUES (?, ?)", edges)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA query_only = ON")

        result = audit_task_graph(self.conn, reference_date=date(2025, 1, 10))

        self.assertTrue(result["ok"])
        self.assertEqual(result["task_count"], 6)
        self.assertEqual(result["dependency_count"], 5)
        self.assertEqual(result["error_count"], 0)
        self.assertEqual(result["warning_count"], 0)
        self.assertEqual(result["findings"], [])
        order = result["topological_order"]
        self.assertCountEqual(order, range(1, 7))
        positions = {task_id: index for index, task_id in enumerate(order)}
        for task_id, predecessor_id in edges:
            self.assertLess(positions[predecessor_id], positions[task_id])
        self.assertEqual(result["critical_path_ids"], [1, 2, 4, 5])
        self.assertIs(self.conn.row_factory, sqlite3.Row)

    def test_reports_all_finding_codes(self):
        self.conn.executescript(
            """
            INSERT INTO tasks (id, parent_id, start_date, due_date, deleted_at) VALUES
                (1, 99, NULL, NULL, NULL),
                (2, 9, '2025-02-10', '2025-02-01', NULL),
                (3, NULL, 'not-a-date', NULL, NULL),
                (4, NULL, NULL, '2025-01-09', NULL),
                (5, NULL, NULL, 'not-a-date', NULL),
                (6, NULL, NULL, NULL, NULL),
                (7, NULL, NULL, NULL, NULL),
                (8, NULL, NULL, NULL, NULL),
                (9, NULL, NULL, NULL, '2025-01-01'),
                (10, NULL, NULL, NULL, NULL);
            INSERT INTO task_dependencies VALUES
                (1, 9), (1, 98), (6, 6), (7, 8), (8, 7), (10, 8), (9, 98);
            """
        )

        result = audit_task_graph(self.conn, reference_date="2025-01-10")

        self.assertFalse(result["ok"])
        self.assertEqual(result["task_count"], 9)
        self.assertEqual(result["dependency_count"], 7)
        self.assertEqual(result["topological_order"], [])
        self.assertEqual(result["critical_path_ids"], [])
        self.assertEqual(result["error_count"], 10)
        self.assertEqual(result["warning_count"], 3)
        self.assertCountEqual(
            [(item["code"], item["severity"], item["task_id"]) for item in result["findings"]],
            [
                ("ORPHAN_PARENT", "error", 1),
                ("ORPHAN_PARENT", "error", 2),
                ("DELETED_PREDECESSOR", "warning", 1),
                ("DELETED_PREDECESSOR", "warning", 1),
                ("SELF_DEPENDENCY", "error", 6),
                ("DEPENDENCY_CYCLE", "error", 6),
                ("DEPENDENCY_CYCLE", "error", 7),
                ("DEPENDENCY_CYCLE", "error", 8),
                ("DEPENDENCY_CYCLE", "error", 10),
                ("INVALID_DATE_RANGE", "error", 2),
                ("INVALID_DATE_RANGE", "error", 3),
                ("INVALID_DATE_RANGE", "error", 5),
                ("OVERDUE_TASK", "warning", 4),
            ],
        )
        self.assertTrue(all(item["message"] for item in result["findings"]))

    def test_overdue_rollup_excludes_closed_deleted_and_not_yet_due_tasks(self):
        self.conn.executemany(
            "INSERT INTO tasks (id, owner, due_date, status, deleted_at) VALUES (?, ?, ?, ?, ?)",
            [
                (1, "Alex", "2025-01-08", "open", None),
                (2, "Alex", " 2025-1-9 ", "open", None),
                (3, "Sam", "2025-01-09", "open", None),
                (4, "Sam", "2025-01-10", "open", None),
                (5, "Sam", "2025-01-11", "open", None),
                (6, "Sam", "2025-01-09", "done", None),
                (7, "Sam", "2025-01-09", "cancelled", None),
                (8, "Sam", "2025-01-09", "已完成", None),
                (9, "Sam", "2025-01-09", "已取消", None),
                (10, "Sam", "2025-01-09", "open", "2025-01-09"),
                (11, "Sam", None, "open", None),
                (12, None, "2025-01-09", "open", None),
            ],
        )

        result = audit_task_graph(self.conn, reference_date=date(2025, 1, 10))

        self.assertTrue(result["ok"])
        self.assertEqual(result["overdue_by_owner"], {"Alex": 2, "Sam": 1, None: 1})
        self.assertEqual(result["warning_count"], 4)
        self.assertEqual([item["task_id"] for item in result["findings"]], [1, 2, 3, 12])

    def test_csv_neutralizes_formulas_in_every_field(self):
        findings = [
            {
                "code": "=1+1",
                "severity": " +1",
                "task_id": "@SUM(A1)",
                "message": '\t-1, "quoted"\nsecond line',
            },
            {"code": "OVERDUE_TASK", "severity": "warning", "task_id": -42, "message": "Late"},
        ]

        rows = list(csv.reader(StringIO(export_graph_findings_csv(findings), newline="")))

        self.assertEqual(
            rows,
            [
                ["code", "severity", "task_id", "message"],
                ["'=1+1", "' +1", "'@SUM(A1)", "'\t-1, \"quoted\"\nsecond line"],
                ["OVERDUE_TASK", "warning", "-42", "Late"],
            ],
        )
