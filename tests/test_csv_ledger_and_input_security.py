"""Regression tests for CSV cells, the funds ledger, and shared input bounds."""

import os
import re
import sqlite3
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from modules import funds_ledger
from modules.csv_security import safe_csv_cell
from modules.input_validation import clean_text, parse_int_text, valid_password


class CsvSecurityTests(unittest.TestCase):
    def test_neutralizes_formulas_after_supported_leading_whitespace(self):
        for prefix in ('', ' ', '\t', '\r', '\n', ' \t\r\n '):
            for formula in ('=1+1', '+1', '-1.25', '@SUM(1,2)'):
                value = prefix + formula
                with self.subTest(value=value):
                    self.assertEqual(safe_csv_cell(value), "'" + value)

        for value in ('\t+cmd', '\r\n@HYPERLINK()', '-1', ' @x'):
            with self.subTest(value=value):
                self.assertEqual(safe_csv_cell(value), "'" + value)

    def test_preserves_safe_text_and_its_whitespace(self):
        for value in (
            '', 'plain ASCII', '中文备注', 'amount=1', "'=1+1",
            ' safe', ' \t normal text ', ' \t\r\n ',
        ):
            with self.subTest(value=value):
                self.assertEqual(safe_csv_cell(value), value)

    def test_neutralizes_leading_controls_without_a_formula_marker(self):
        for value in ('\tfoo', '\rfoo', '\nfoo'):
            with self.subTest(value=value):
                self.assertEqual(safe_csv_cell(value), "'" + value)

    def test_preserves_int_and_float_values_without_coercion(self):
        for value in (0, -42, 9007199254740993, 0.0, -1.25):
            with self.subTest(value=value):
                self.assertIs(safe_csv_cell(value), value)

    def test_handles_none_and_other_non_numeric_cell_types(self):
        for value, expected in (
            (None, ''),
            (True, 'True'),
            (False, 'False'),
            (Decimal('1.20'), '1.20'),
            (Decimal('-1.20'), "'-1.20"),
        ):
            with self.subTest(value=value):
                self.assertEqual(safe_csv_cell(value), expected)


class FundsLedgerTests(unittest.TestCase):
    def setUp(self):
        tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(tmpdir.cleanup)
        self.directory = Path(tmpdir.name)

    def _open_revision_db(self):
        conn = sqlite3.connect(self.directory / 'revisions.db')
        self.addCleanup(conn.close)
        conn.row_factory = sqlite3.Row
        conn.execute('CREATE TABLE records (id INTEGER PRIMARY KEY, notes TEXT NOT NULL)')
        funds_ledger.migrate(conn)
        conn.commit()
        return conn

    def test_migrate_is_idempotent_and_tracks_insert_update_and_delete(self):
        conn = self._open_revision_db()
        self.assertEqual(funds_ledger.status(conn), {
            'id': 1,
            'revision': 0,
            'synced_revision': -1,
            'state': 'pending',
            'last_attempt': '',
            'last_error': '',
        })
        funds_ledger.synced(conn, 0)

        for revision, statement in enumerate((
            "INSERT INTO records (id, notes) VALUES (1, 'first')",
            "UPDATE records SET notes = 'edited' WHERE id = 1",
            'DELETE FROM records WHERE id = 1',
        ), start=1):
            with self.subTest(statement=statement):
                conn.execute(statement)
                state = funds_ledger.status(conn)
                self.assertEqual(state['revision'], revision)
                self.assertEqual(state['synced_revision'], 0)
                self.assertEqual(state['state'], 'pending')
                funds_ledger.migrate(conn)
                self.assertEqual(funds_ledger.status(conn), state)

    def test_record_rollback_also_rolls_back_the_revision(self):
        conn = self._open_revision_db()
        funds_ledger.synced(conn, 0)
        synced_state = funds_ledger.status(conn)

        conn.execute('INSERT INTO records (notes) VALUES (?)', ('待回滚',))
        self.assertEqual(funds_ledger.status(conn)['revision'], 1)
        self.assertEqual(funds_ledger.status(conn)['state'], 'pending')
        conn.rollback()

        self.assertEqual(conn.execute('SELECT COUNT(*) FROM records').fetchone()[0], 0)
        self.assertEqual(funds_ledger.status(conn), synced_state)

    def test_syncing_an_older_snapshot_leaves_newer_changes_pending(self):
        conn = self._open_revision_db()
        conn.execute('INSERT INTO records (notes) VALUES (?)', ('first',))
        snapshot_revision = funds_ledger.status(conn)['revision']
        conn.execute('INSERT INTO records (notes) VALUES (?)', ('second',))

        funds_ledger.synced(conn, snapshot_revision)
        state = funds_ledger.status(conn)
        self.assertEqual(state['revision'], 2)
        self.assertEqual(state['synced_revision'], 1)
        self.assertEqual(state['state'], 'pending')
        self.assertFalse(conn.in_transaction)

        funds_ledger.synced(conn, state['revision'])
        state = funds_ledger.status(conn)
        self.assertEqual(state['synced_revision'], state['revision'])
        self.assertEqual(state['state'], 'ok')
        self.assertTrue(state['last_attempt'])

    def test_failure_retains_only_the_error_type_and_retry_clears_it(self):
        conn = self._open_revision_db()
        funds_ledger.failed(conn, OSError('private ledger destination'))

        state = funds_ledger.status(conn)
        self.assertEqual(state['state'], 'failed')
        self.assertEqual(state['revision'], 0)
        self.assertEqual(state['synced_revision'], -1)
        self.assertEqual(state['last_error'], 'OSError')
        self.assertTrue(state['last_attempt'])
        self.assertFalse(conn.in_transaction)

        funds_ledger.synced(conn, state['revision'])
        state = funds_ledger.status(conn)
        self.assertEqual(state['state'], 'ok')
        self.assertEqual(state['last_error'], '')

        funds_ledger.failed(conn, ValueError('late error'))
        self.assertEqual(funds_ledger.status(conn), state)

    def _open_funds_client(self):
        # Use the application fixture and path overrides from the money regression suite.
        from test_tasks import app_module
        from modules import funds

        self.ledger_path = self.directory / 'projection' / 'ledger.txt'
        self.ledger_path.parent.mkdir()
        ledger_paths = patch.multiple(
            funds,
            FUNDS_DIR=str(self.directory),
            FUNDS_DB=str(self.directory / 'funds.db'),
            FUNDS_TXT=str(self.ledger_path),
            _ledger_lock=funds.InvoiceFileLock(str(self.directory / '.funds-ledger.lock')),
        )
        ledger_paths.start()
        self.addCleanup(ledger_paths.stop)
        funds.init_funds_db()

        client = app_module.app.test_client()
        login = client.post('/login', json={
            'username': 'admin', 'password': 'ci-test-password-only',
        }).get_json()
        self.assertTrue(login['ok'])
        return client

    def _funds_json(self, response):
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        data = response.get_json()
        self.assertEqual(data['code'], 0, data)
        return data

    def _create_record(self, client, amount, notes, *, record_type='进'):
        record = {
            'request_id': uuid4().hex,
            'record_type': record_type,
            'amount': amount,
            'record_date': '2026-11-01',
            'source_dest': 'Ledger regression test',
            'notes': notes,
        }
        if record_type == '出':
            record.update(applicant='Test applicant', handler='Test handler', invoice_count=1)
        return self._funds_json(client.post('/funds/api/records', json=record))

    def test_empty_ledger_has_zero_records_and_zero_cent_totals(self):
        client = self._open_funds_client()

        summary = self._funds_json(client.get('/funds/api/stats'))['data']

        self.assertEqual(summary['record_count'], 0)
        for field in ('total_in', 'total_out', 'approved_out', 'unapproved_out', 'balance'):
            with self.subTest(field=field):
                self.assertEqual(summary[field], '0.00')
                self.assertEqual(summary[f'{field}_cents'], '0')

    def test_sync_renders_exact_amounts_negative_balance_and_unicode_notes(self):
        client = self._open_funds_client()
        self._create_record(client, '0.10', '第一笔收入')
        self._create_record(client, '0.20', '第二笔收入')
        expense = self._create_record(client, '5.00', '设备报销', record_type='出')
        self._funds_json(client.post(f"/funds/api/records/{expense['id']}/review", json={
            'version': expense['version'],
        }))

        summary = self._funds_json(client.get('/funds/api/stats'))['data']
        self.assertEqual(summary['record_count'], 3)
        self.assertEqual(summary['total_in'], '0.30')
        self.assertEqual(summary['total_in_cents'], '30')
        self.assertEqual(summary['total_out_cents'], '500')
        self.assertEqual(summary['balance_cents'], '-470')
        self.assertEqual(summary['balance'], '-4.70')

        rendered = self.ledger_path.read_text(encoding='utf-8-sig')
        for value in ('第一笔收入', '第二笔收入', '设备报销'):
            with self.subTest(note=value):
                self.assertIn(value, rendered)
        for amount in ('0.10', '0.20', '5.00', '-4.70'):
            with self.subTest(amount=amount):
                self.assertRegex(rendered, rf'(?<![\d.]){re.escape(amount)}(?![\d.])')

    def test_sync_atomically_replaces_the_file_and_removes_temporary_files(self):
        client = self._open_funds_client()
        self._create_record(client, '0.10', 'First version')
        original = self.ledger_path.read_bytes()
        original_entries = set(self.directory.iterdir())
        replacements = []
        real_replace = os.replace

        def observe_replace(source, destination, *args, **kwargs):
            if Path(destination) == self.ledger_path:
                temporary_path = Path(source)
                replacements.append((
                    temporary_path, temporary_path.read_bytes(), self.ledger_path.read_bytes(),
                ))
            return real_replace(source, destination, *args, **kwargs)

        with patch.object(os, 'replace', side_effect=observe_replace):
            self._create_record(client, '0.20', 'Second version')

        self.assertTrue(replacements, 'Expected the ledger writer to replace the destination')
        self.assertEqual(replacements[0][2], original)
        updated = self.ledger_path.read_bytes()
        self.assertEqual(updated, replacements[-1][1])
        self.assertNotEqual(updated, original)
        self.assertIn(b'Second version', updated)
        for source, _, _ in replacements:
            with self.subTest(source=source):
                self.assertNotEqual(source, self.ledger_path)
                self.assertFalse(source.exists())
        self.assertEqual(list(self.ledger_path.parent.iterdir()), [self.ledger_path])
        self.assertEqual(set(self.directory.iterdir()) - original_entries, set())


class InputValidationTests(unittest.TestCase):
    def test_valid_password_accepts_both_length_limits_and_counts_characters(self):
        for value in ('a' * 8, 'a' * 1024, '密' * 8, ' ' * 8, '\tPass  \n'):
            with self.subTest(value=value):
                self.assertIs(valid_password(value), True)

    def test_valid_password_rejects_out_of_bounds_and_non_string_values(self):
        for value in ('', 'a' * 7, 'a' * 1025, b'password', 12345678, True, None, ['a'] * 8):
            with self.subTest(value=value):
                self.assertIs(valid_password(value), False)

    def test_clean_text_trims_edges_and_counts_length_before_trimming(self):
        self.assertEqual(clean_text(' 采购 ', '备注', 4), '采购')
        self.assertEqual(clean_text('采购', '备注', 2, allow_newlines=False), '采购')
        with self.assertRaisesRegex(ValueError, '备注'):
            clean_text(' 采购 ', '备注', 3)

    def test_clean_text_distinguishes_required_and_optional_empty_values(self):
        for value in (None, '', ' \t\r\n\u3000 '):
            with self.subTest(value=value):
                self.assertEqual(clean_text(value, '备注', 20, required=False), '')
                with self.assertRaisesRegex(ValueError, '备注'):
                    clean_text(value, '备注', 20)
        self.assertEqual(clean_text('', '备注', 0, required=False), '')

    def test_clean_text_rejects_non_string_values_even_when_optional(self):
        for value in (True, 123, 1.5, b'text', [], {}):
            with self.subTest(value=value):
                with self.assertRaisesRegex(ValueError, '备注'):
                    clean_text(value, '备注', 20, required=False)

    def test_clean_text_only_permits_tabs_and_newlines_in_multiline_mode(self):
        value = '审批\r\n流程\t完成'
        self.assertEqual(clean_text(value, '备注', 20), value)
        for char in ('\t', '\r', '\n'):
            with self.subTest(char=char):
                with self.assertRaisesRegex(ValueError, '备注'):
                    clean_text(char + '采购', '备注', 20, allow_newlines=False)

    def test_clean_text_rejects_other_ascii_controls_and_delete(self):
        for codepoint in (*range(32), 127):
            char = chr(codepoint)
            if char in '\t\r\n':
                continue
            with self.subTest(codepoint=codepoint):
                with self.assertRaisesRegex(ValueError, '备注'):
                    clean_text('采' + char + '购', '备注', 20)

    def test_parse_int_text_accepts_zero_leading_zeros_and_the_19_digit_limit(self):
        largest = 9999999999999999999
        for value, expected in (
            (0, 0), ('0', 0), ('00042', 42), (largest, largest), (str(largest), largest),
        ):
            with self.subTest(value=value):
                parsed = parse_int_text(value, '编号')
                self.assertIs(type(parsed), int)
                self.assertEqual(parsed, expected)

    def test_parse_int_text_rejects_out_of_range_ints_and_overlong_strings(self):
        for value in (-1, 10**19, '1' + '0' * 19, '0' * 20):
            with self.subTest(value=value):
                with self.assertRaisesRegex(ValueError, '编号'):
                    parse_int_text(value, '编号')

    def test_parse_int_text_rejects_malformed_text_and_unsupported_types(self):
        for value in (
            '', ' 1', '1 ', '1\n', '\t1', '+1', '-1', '1.0', '1e2', '1_000', '1,000',
            '0x10', '1\x002', '１２', '١٢', '²', True, False, None, 1.0, b'12', [], {},
        ):
            with self.subTest(value=value):
                with self.assertRaisesRegex(ValueError, '编号'):
                    parse_int_text(value, '编号')

    def test_parse_int_text_honors_custom_digit_limits_for_ints_and_strings(self):
        self.assertEqual(parse_int_text(999, '编号', max_digits=3), 999)
        self.assertEqual(parse_int_text('999', '编号', max_digits=3), 999)
        self.assertEqual(parse_int_text('000', '编号', max_digits=3), 0)
        for value in (1000, '1000', '0000'):
            with self.subTest(value=value):
                with self.assertRaisesRegex(ValueError, '编号'):
                    parse_int_text(value, '编号', max_digits=3)


if __name__ == '__main__':
    unittest.main()
