"""Boundary tests for CSV exports, task validation, and integer-cent handling."""

import csv
import io
import sqlite3
import unittest
from decimal import Decimal

from modules.csv_security import safe_csv_cell
from modules.input_validation import clean_text, valid_password
from modules.money import MAX_CENTS, format_cents, to_cents
from modules.task_validation import (
    MAX_SQLITE_INTEGER,
    InvalidIdError,
    creates_cycle,
    normalize_ids,
    parse_id,
    validate_dates,
)


class CsvSecurityStressTests(unittest.TestCase):
    def assert_csv_round_trip(self, cells, expected):
        stream = io.StringIO(newline="")
        csv.writer(stream).writerows((cell,) for cell in cells)
        stream.seek(0)
        self.assertEqual(list(csv.reader(stream)), [[cell] for cell in expected])

    def test_formula_prefixes_are_neutralized_after_csv_round_trip(self):
        formulas = ("=1+1", "+1", "-1", "@SUM(1,2)", '=IF(1,"中文,\n下一行","")')
        unsafe = [
            prefix + formula
            for prefix in ("", " ", "\t", "\r", "\n", " \t\r\n ")
            for formula in formulas
        ]
        unsafe.extend(prefix + "中文" for prefix in "\t\r\n")
        safe = ["  中文", '中文,"引号"\r\n下一行', "a=b"]
        self.assert_csv_round_trip(
            [safe_csv_cell(value) for value in unsafe + safe],
            ["'" + value for value in unsafe] + safe,
        )

    def test_ints_and_floats_keep_their_values_and_types(self):
        values = (0, 1, -1, 2**80, -(2**80), 0.0, -0.0, 1.25, -3.5)
        cells = [safe_csv_cell(value) for value in values]
        for value, cell in zip(values, cells):
            with self.subTest(value=value):
                self.assertIs(type(cell), type(value))
                self.assertEqual(cell, value)
        self.assert_csv_round_trip(cells, [str(value) for value in values])

    def test_bool_none_and_decimal_export_as_text(self):
        values = (True, False, None, Decimal("12.3400"), Decimal("-12.3400"))
        expected = ["True", "False", "", "12.3400", "'-12.3400"]
        cells = [safe_csv_cell(value) for value in values]
        self.assertEqual(cells, expected)
        self.assert_csv_round_trip(cells, expected)


class TaskScheduleBoundaryTests(unittest.TestCase):
    def test_dates_accept_leap_days_equal_dates_and_missing_endpoints(self):
        for start, due in (
            ("2000-02-29", "2000-03-01"),
            (" 2024-02-29 ", "2024-02-29"),
            (None, ""),
            ("", None),
            (None, "2025-01-01"),
            ("2025-01-01", ""),
            (" \t ", "2025-01-01"),
        ):
            with self.subTest(start=start, due=due):
                self.assertIsNone(validate_dates(start, due))

    def test_dates_reject_invalid_endpoints_and_reversed_ranges(self):
        for value in ("2100-02-29", "2025-02-29", "2024-04-31", "02/29/2024",
                      "2024/02/29", "2024-02-29T00:00:00", 20240229, False):
            with self.subTest(value=value):
                self.assertIsInstance(validate_dates(value, None), str)
                self.assertIsInstance(validate_dates(None, value), str)
        self.assertIsInstance(validate_dates("2024-03-01", "2024-02-29"), str)

    def open_graph(self):
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.executescript("""
            CREATE TABLE tasks (id INTEGER PRIMARY KEY, parent_id INTEGER, deleted_at TEXT);
            CREATE TABLE task_dependencies (task_id INTEGER, predecessor_id INTEGER);
        """)
        return db

    def test_dependency_cycles_and_diamond_dag(self):
        db = self.open_graph()
        db.executemany(
            "INSERT INTO task_dependencies VALUES (?, ?)",
            [(1, 2), (2, 3), (3, 4), (4, 5), (6, 7), (6, 8), (7, 9), (8, 9)],
        )
        for task_id, targets, expected in (
            (1, [1], True),       # Self-loop
            (2, [1], True),       # Two nodes
            (5, [1], True),       # Five-node cycle
            (10, [6], False),     # Both arms of the diamond reach node 9
            (5, [6], False),      # Edge between disconnected components
            (5, [6, 1], True),    # A later target can close the cycle
            (5, [], False),
        ):
            with self.subTest(task_id=task_id, targets=targets):
                self.assertEqual(
                    creates_cycle(db, "task_dependencies", "predecessor_id", task_id, targets),
                    expected,
                )

    def test_cycle_detection_follows_edges_through_soft_deleted_nodes(self):
        db = self.open_graph()
        db.executemany(
            "INSERT INTO tasks VALUES (?, ?, ?)",
            [(1, None, None), (2, 1, "2025-01-01"), (3, 2, None), (4, None, None)],
        )
        db.executemany("INSERT INTO task_dependencies VALUES (?, ?)", [(2, 1), (3, 2)])
        for table, edge in (("tasks", "parent_id"), ("task_dependencies", "predecessor_id")):
            with self.subTest(table=table):
                self.assertTrue(creates_cycle(db, table, edge, 1, [3]))
                self.assertFalse(creates_cycle(db, table, edge, 4, [3]))


class InputAndIdBoundaryTests(unittest.TestCase):
    def test_normalize_ids_preserves_order_and_rejects_invalid_or_duplicate_ids(self):
        maximum = MAX_SQLITE_INTEGER
        self.assertEqual(normalize_ids([maximum, "1"], "id"), ([maximum, 1], None))
        self.assertEqual(normalize_ids([1, str(maximum)], "id"), ([1, maximum], None))
        self.assertEqual(normalize_ids(None, "id"), ([], None))
        for value in (
            [2, 0], [2, -1], [2, True], [2, False], [2, 1.0], [2, maximum + 1],
            [2, str(maximum + 1)], [1, 1], [1, "1"], ["01", 1],
        ):
            with self.subTest(value=value):
                ids, error = normalize_ids(value, "id")
                self.assertIsNone(ids)
                self.assertIsInstance(error, str)

    def test_parse_id_respects_sqlite_limits_and_nullability(self):
        maximum = MAX_SQLITE_INTEGER
        for nullable in (True, False):
            self.assertEqual(parse_id(1, "id", nullable=nullable), 1)
            for value in (maximum, str(maximum)):
                self.assertEqual(parse_id(value, "id", nullable=nullable), maximum)
            for value in (-1, True, False, 1.0, maximum + 1, str(maximum + 1)):
                with self.subTest(value=value, nullable=nullable), self.assertRaises(InvalidIdError):
                    parse_id(value, "id", nullable=nullable)
        for value in (None, "", 0, "0"):
            with self.subTest(value=value):
                self.assertIsNone(parse_id(value, "id"))
                with self.assertRaises(InvalidIdError):
                    parse_id(value, "id", nullable=False)

    def test_clean_text_checks_length_requiredness_and_controls(self):
        self.assertEqual(clean_text(" 中文 ", "text", 4), "中文")
        self.assertEqual(clean_text("甲\t乙\r\n丙", "text", 6), "甲\t乙\r\n丙")
        for value in (None, "", " \t "):
            with self.subTest(value=value):
                self.assertEqual(clean_text(value, "text", 4, required=False), "")
        for value in (" 中文  ", None, "   ", 1, "甲\x00", "甲\x1f", "甲\x7f"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                clean_text(value, "text", 4)
        for control in "\n\r\t":
            with self.subTest(control=control), self.assertRaises(ValueError):
                clean_text("甲" + control, "text", 4, allow_newlines=False)
        self.assertEqual(clean_text("甲乙", "text", 2, allow_newlines=False), "甲乙")

    def test_password_length_is_inclusive_and_counts_characters(self):
        for value in ("密" * 8, "密" * 1024, " " * 8):
            with self.subTest(length=len(value)):
                self.assertTrue(valid_password(value))
        for value in ("密" * 7, "密" * 1025, None, 12345678, b"abcdefgh"):
            with self.subTest(value=value):
                self.assertFalse(valid_password(value))


class MoneyFuzzBoundaryTests(unittest.TestCase):
    def test_half_up_across_nine_hundred_subcent_strings(self):
        for cents in range(150):
            units, fraction = divmod(cents, 100)
            for tail in (0, 1, 499, 500, 501, 999):
                amount = f"{units}.{fraction:02d}{tail:03d}"
                with self.subTest(amount=amount):
                    self.assertEqual(to_cents(amount), cents + int(tail >= 500))

    def test_scientific_notation_and_sqlite_cent_ceiling(self):
        for amount, expected in (
            ("49e-4", 0), ("5e-3", 1), ("1e-9999", 0), ("+1.005E+0", 101),
            ("1.25e3", 125_000), ("9.223372036854775807e16", MAX_CENTS),
            ("92233720368547758.065", MAX_CENTS), ("92233720368547758.07", MAX_CENTS),
        ):
            with self.subTest(amount=amount):
                self.assertEqual(to_cents(amount), expected)

    def test_overlong_malformed_and_overflow_amounts_are_rejected(self):
        longest = "0" * 127 + "1"
        self.assertEqual(to_cents(longest), 100)
        for amount in (
            "0" + longest, "9" * 4096, "1e999999", "1e+", "NaN", "Infinity",
            "92233720368547758.0701", "92233720368547758.08",
        ):
            with self.subTest(amount=amount[:40], length=len(amount)), self.assertRaises(ValueError):
                to_cents(amount)

    def test_format_cents_groups_and_preserves_unbounded_signed_totals(self):
        for cents, expected in (
            (0, "0.00"),
            (-1, "-0.01"),
            (123_456_789, "1,234,567.89"),
            (MAX_CENTS + 1, "92,233,720,368,547,758.08"),
            (-(MAX_CENTS + 2), "-92,233,720,368,547,758.09"),
        ):
            with self.subTest(cents=cents):
                grouped = format_cents(cents, grouping=True)
                self.assertEqual(grouped, expected)
                self.assertEqual(format_cents(cents), expected.replace(",", ""))
                self.assertEqual(int(grouped.replace(",", "").replace(".", "")), cents)
