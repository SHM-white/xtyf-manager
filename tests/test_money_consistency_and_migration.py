"""Regression tests for exact cents, legacy funds migration, and the ledger API."""

import csv
import io
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from test_tasks import app_module
from modules import funds
from modules.funds_migrations import migrate
from modules.money import format_cents, money_fields, to_cents


class MoneyModuleTests(unittest.TestCase):
    def test_decimal_addition_avoids_binary_float_error(self):
        cents = to_cents('0.10') + to_cents('0.20')
        self.assertEqual(cents, 30)
        self.assertEqual(format_cents(cents), '0.30')

    def test_round_half_up_boundaries(self):
        for amount, cents in (('1.005', 101), ('0.005', 1), ('2.675', 268), ('0.004', 0)):
            with self.subTest(amount=amount):
                self.assertEqual(to_cents(amount), cents)
        with self.assertRaises(ValueError):
            to_cents('0.004', positive=True)

    def test_formats_negative_balances(self):
        self.assertEqual(format_cents(-369), '-3.69')
        self.assertEqual(format_cents(-1234567, grouping=True), '-12,345.67')

    def test_preserves_precision_above_javascript_safe_integer(self):
        amount = '90071992547409.93'
        cents = to_cents(amount)
        self.assertEqual(cents, 9007199254740993)
        self.assertEqual(format_cents(cents), amount)
        self.assertEqual(money_fields(cents), {
            'amount': amount,
            'amount_cents': '9007199254740993',
        })

    def test_rejects_invalid_amounts(self):
        for amount in (True, False, None, [], 'NaN', 'Infinity', '-1.00'):
            with self.subTest(amount=amount):
                with self.assertRaises(ValueError):
                    to_cents(amount)


class FundsMigrationTests(unittest.TestCase):
    def _create_legacy_table(self, conn):
        # Start before review columns were introduced to exercise transactional DDL.
        conn.execute("""
            CREATE TABLE records (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                record_type TEXT NOT NULL CHECK(record_type IN ('进', '出')),
                amount REAL NOT NULL,
                category TEXT DEFAULT '',
                source_dest TEXT DEFAULT '',
                applicant TEXT DEFAULT '',
                invoice_count INTEGER DEFAULT 0,
                handler TEXT DEFAULT '',
                record_date TEXT NOT NULL,
                notes TEXT DEFAULT '',
                created_at TEXT DEFAULT (datetime('now','localtime'))
            )
        """)

    def test_migrates_legacy_real_table_preserving_ids_sequence_and_raw_values(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            with closing(sqlite3.connect(Path(tmpdir) / 'funds.db')) as conn:
                self._create_legacy_table(conn)
                conn.executemany(
                    'INSERT INTO records (id, record_type, amount, record_date) VALUES (?, ?, ?, ?)',
                    [(3, '进', 0.1, '2026-11-01'), (7, '出', 1.005, '2026-11-01')],
                )
                conn.execute("UPDATE sqlite_sequence SET seq = 10 WHERE name = 'records'")
                conn.commit()

                records_sql = 'SELECT id, amount_cents, amount FROM records ORDER BY id'
                raw_sql = 'SELECT record_id, amount, typeof(amount) FROM funds_legacy_amounts ORDER BY record_id'
                sequence_sql = "SELECT seq FROM sqlite_sequence WHERE name = 'records'"
                versions_sql = 'SELECT version FROM funds_money_migrations'

                migrate(conn)

                records = conn.execute(records_sql).fetchall()
                raw_amounts = conn.execute(raw_sql).fetchall()
                sequence = conn.execute(sequence_sql).fetchone()
                self.assertEqual(records, [(3, 10, '0.10'), (7, 101, '1.01')])
                self.assertEqual(raw_amounts, [(3, 0.1, 'real'), (7, 1.005, 'real')])
                self.assertIsNotNone(sequence)
                self.assertGreaterEqual(sequence[0], 10)
                self.assertEqual(conn.execute(versions_sql).fetchall(), [(1,)])

                migrate(conn)

                self.assertEqual(conn.execute(records_sql).fetchall(), records)
                self.assertEqual(conn.execute(raw_sql).fetchall(), raw_amounts)
                self.assertEqual(conn.execute(sequence_sql).fetchone(), sequence)
                self.assertEqual(conn.execute(versions_sql).fetchall(), [(1,)])

    def test_invalid_legacy_amount_rolls_back_cleanly(self):
        for bad_amount in ('bad', -5.0, 0.001):
            with self.subTest(amount=bad_amount), tempfile.TemporaryDirectory() as tmpdir:
                with closing(sqlite3.connect(Path(tmpdir) / 'funds.db')) as conn:
                    self._create_legacy_table(conn)
                    conn.executemany(
                        'INSERT INTO records (id, record_type, amount, record_date) VALUES (?, ?, ?, ?)',
                        [(3, '进', 0.1, '2026-11-01'), (7, '出', bad_amount, '2026-11-01')],
                    )
                    conn.commit()
                    original_schema = conn.execute('PRAGMA table_xinfo(records)').fetchall()
                    original_rows = conn.execute('SELECT * FROM records ORDER BY id').fetchall()

                    with self.assertRaises(RuntimeError):
                        migrate(conn)

                    self.assertFalse(conn.in_transaction)
                    self.assertEqual(conn.execute('PRAGMA table_xinfo(records)').fetchall(), original_schema)
                    self.assertEqual(conn.execute('SELECT * FROM records ORDER BY id').fetchall(), original_rows)
                    tables = {name for name, in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
                    self.assertNotIn('funds_legacy_amounts', tables)
                    self.assertNotIn('records_before_cents', tables)
                    if 'funds_money_migrations' in tables:
                        self.assertIsNone(conn.execute(
                            'SELECT version FROM funds_money_migrations WHERE version = 1'
                        ).fetchone())

                    conn.execute('UPDATE records SET amount = ? WHERE id = ?', ('2.50', 7))
                    conn.commit()
                    migrate(conn)

                    self.assertEqual(conn.execute(
                        'SELECT id, amount_cents FROM records ORDER BY id'
                    ).fetchall(), [(3, 10), (7, 250)])
                    self.assertEqual(conn.execute('SELECT version FROM funds_money_migrations').fetchall(), [(1,)])


class FundsMoneyApiConsistencyTests(unittest.TestCase):
    def setUp(self):
        self.client = app_module.app.test_client()
        login = self.client.post('/login', json={
            'username': 'admin', 'password': 'ci-test-password-only',
        }).get_json()
        self.assertTrue(login['ok'])
        self.tag = f'money-{uuid4().hex}'

        # /api/stats aggregates the entire ledger, so isolate it from other tests.
        tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(tmpdir.cleanup)
        ledger_dir = Path(tmpdir.name)
        ledger_paths = patch.multiple(
            funds,
            FUNDS_DIR=str(ledger_dir),
            FUNDS_DB=str(ledger_dir / 'funds.db'),
            FUNDS_TXT=str(ledger_dir / 'ledger.txt'),
            _ledger_lock=funds.InvoiceFileLock(str(ledger_dir / '.funds-ledger.lock')),
        )
        ledger_paths.start()
        self.addCleanup(ledger_paths.stop)
        funds.init_funds_db()

    def _ok_json(self, response):
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        data = response.get_json()
        self.assertEqual(data['code'], 0, data)
        return data

    def _create_record(self, amount, *, record_type='进'):
        data = {
            'request_id': uuid4().hex,
            'record_type': record_type,
            'amount': amount,
            'record_date': '2026-11-01',
            'source_dest': self.tag,
            'notes': self.tag,
        }
        if record_type == '出':
            data.update(applicant='Test applicant', handler='Test handler', invoice_count=1)
        return self._ok_json(self.client.post('/funds/api/records', json=data))

    def _review_record(self, record):
        return self._ok_json(self.client.post(f"/funds/api/records/{record['id']}/review", json={
            'version': record['version'],
        }))

    def test_list_summary_and_export_agree_to_exact_cent(self):
        first = self._create_record('0.10')
        second = self._create_record('0.20')
        rounded = self._create_record('1.005')
        expense = self._create_record('5.00', record_type='出')
        self._review_record(expense)

        expected = {
            first['id']: ('进', '0.10', '10'),
            second['id']: ('进', '0.20', '20'),
            rounded['id']: ('进', '1.01', '101'),
            expense['id']: ('出', '5.00', '500'),
        }
        query = {'keyword': self.tag}
        records = self._ok_json(self.client.get('/funds/api/records', query_string=query))
        rows = records['data']
        self.assertEqual(records['pagination']['total'], 4)
        self.assertCountEqual([row['id'] for row in rows], list(expected))
        self.assertEqual({
            row['id']: (row['record_type'], row['amount'], row['amount_cents']) for row in rows
        }, expected)

        summary = self._ok_json(self.client.get('/funds/api/stats', query_string=query))['data']
        self.assertEqual(summary['record_count'], len(rows))
        income_cents = sum(int(row['amount_cents']) for row in rows if row['record_type'] == '进')
        expense_cents = sum(int(row['amount_cents']) for row in rows if row['record_type'] == '出')
        for field, amount, cents in (
            ('total_in', '1.31', income_cents),
            ('total_out', '5.00', expense_cents),
            ('approved_out', '5.00', expense_cents),
            ('balance', '-3.69', income_cents - expense_cents),
        ):
            with self.subTest(field=field):
                self.assertEqual(summary[field], amount)
                self.assertEqual(summary[f'{field}_cents'], str(cents))
        self.assertEqual(summary['unapproved_out'], '0.00')
        self.assertEqual(summary['unapproved_out_cents'], '0')

        response = self.client.get('/funds/api/export', query_string=query)
        try:
            self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
            exported = list(csv.DictReader(io.StringIO(response.get_data().decode('utf-8-sig'))))
        finally:
            response.close()
        self.assertCountEqual([int(row['ID']) for row in exported], list(expected))
        self.assertEqual({int(row['ID']): (row['类型'], row['金额']) for row in exported}, {
            row['id']: (row['record_type'], row['amount']) for row in rows
        })

    def test_equal_value_edit_preserves_review_while_change_reopens(self):
        created = self._create_record('10.00', record_type='出')
        path = f"/funds/api/records/{created['id']}"
        review = self._review_record(created)
        version = review['version']
        reviewed = self._ok_json(self.client.get(path))['data']
        self.assertEqual(reviewed['review_status'], '已审核')
        self.assertTrue(reviewed['reviewed_by'])
        self.assertTrue(reviewed['reviewed_at'])

        same = self._ok_json(self.client.put(path, json={'version': version, 'amount': '10.0'}))
        self.assertEqual((same['amount'], same['amount_cents']), ('10.00', '1000'))
        self.assertEqual(same['version'], version)
        self.assertEqual(self._ok_json(self.client.get(path))['data'], reviewed)

        changed = self._ok_json(self.client.put(path, json={'version': version, 'amount': '10.01'}))
        self.assertEqual((changed['amount'], changed['amount_cents']), ('10.01', '1001'))
        self.assertEqual(changed['version'], version + 1)
        self.assertIs(changed['review_required'], True)
        reopened = self._ok_json(self.client.get(path))['data']
        self.assertEqual((reopened['amount'], reopened['amount_cents']), ('10.01', '1001'))
        self.assertEqual(reopened['version'], version + 1)
        self.assertEqual(reopened['review_status'], '待审核')
        self.assertEqual(reopened['reviewed_by'], '')
        self.assertEqual(reopened['reviewed_at'], '')


if __name__ == '__main__':
    unittest.main()
