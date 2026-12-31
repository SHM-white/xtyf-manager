"""Server-side pagination tests for the funds ledger API."""
import csv
import io
import unittest
from uuid import uuid4

from test_tasks import app_module
from modules import funds


class FundsPaginationTests(unittest.TestCase):
    def setUp(self):
        self.client = app_module.app.test_client()
        login = self.client.post('/login', json={
            'username': 'admin', 'password': 'ci-test-password-only',
        }).get_json()
        self.assertTrue(login['ok'])
        self.tag = f'pg-{uuid4().hex[:10]}'

    def _create_record(self, *, record_date='2026-11-01', amount='10.00', record_type='进',
                       source_dest=None, review=False):
        resp = self.client.post('/funds/api/records', json={
            'request_id': uuid4().hex,
            'record_type': record_type,
            'amount': amount,
            'record_date': record_date,
            'source_dest': source_dest or self.tag,
            'notes': self.tag,
        })
        self.assertEqual(resp.status_code, 200, resp.get_data(as_text=True))
        data = resp.get_json()
        if review:
            rev = self.client.post(f"/funds/api/records/{data['id']}/review", json={
                'version': data['version'],
            })
            self.assertEqual(rev.status_code, 200, rev.get_data(as_text=True))
        return data['id']

    def test_same_date_pagination_has_no_duplicates_or_skips(self):
        created_ids = [
            self._create_record(record_date='2026-11-02', amount=f'{i + 1}.00')
            for i in range(5)
        ]
        page1 = self.client.get('/funds/api/records', query_string={
            'keyword': self.tag, 'sort_by': 'record_date', 'sort_order': 'DESC',
            'page': 1, 'page_size': 2,
        }).get_json()
        page2 = self.client.get('/funds/api/records', query_string={
            'keyword': self.tag, 'sort_by': 'record_date', 'sort_order': 'DESC',
            'page': 2, 'page_size': 2,
        }).get_json()
        page3 = self.client.get('/funds/api/records', query_string={
            'keyword': self.tag, 'sort_by': 'record_date', 'sort_order': 'DESC',
            'page': 3, 'page_size': 2,
        }).get_json()

        self.assertEqual(page1['pagination'], {
            'page': 1, 'page_size': 2, 'total': 5, 'total_pages': 3,
            'has_prev': False, 'has_next': True,
        })
        self.assertEqual(page3['pagination'], {
            'page': 3, 'page_size': 2, 'total': 5, 'total_pages': 3,
            'has_prev': True, 'has_next': False,
        })
        seen = [r['id'] for p in (page1, page2, page3) for r in p['data']]
        self.assertEqual(seen, sorted(created_ids, reverse=True))

    def test_out_of_range_page_clamps_to_last_page(self):
        ids = [self._create_record(record_date='2026-11-03') for _ in range(3)]
        res = self.client.get('/funds/api/records', query_string={
            'keyword': self.tag, 'page': 99, 'page_size': 2,
        }).get_json()
        self.assertEqual(res['pagination']['page'], 2)
        self.assertEqual(res['pagination']['total_pages'], 2)
        self.assertEqual([r['id'] for r in res['data']], [min(ids)])

    def test_review_filter_applies_before_pagination(self):
        pending_ids = [self._create_record(review=False) for _ in range(3)]
        self._create_record(review=True)
        self._create_record(review=True)
        res = self.client.get('/funds/api/records', query_string={
            'keyword': self.tag, 'review_status': 'pending', 'page': 1, 'page_size': 2,
        }).get_json()
        self.assertEqual(res['pagination']['total'], 3)
        self.assertEqual(res['pagination']['total_pages'], 2)
        self.assertTrue(all(r['id'] in pending_ids for r in res['data']))

    def test_export_csv_remains_unpaginated(self):
        created_ids = [self._create_record(record_date='2026-11-04') for _ in range(4)]
        resp = self.client.get('/funds/api/export', query_string={
            'keyword': self.tag, 'page': 1, 'page_size': 1,
        })
        self.assertEqual(resp.status_code, 200)
        text = resp.get_data(as_text=True).lstrip('\ufeff')
        rows = list(csv.reader(io.StringIO(text)))[1:]
        self.assertEqual([int(r[0]) for r in rows], sorted(created_ids, reverse=True))

    def test_invalid_pagination_params_return_400(self):
        for params in (
            {'page': '0'},
            {'page': '-1'},
            {'page': 'abc'},
            {'page_size': '0'},
            {'page_size': '201'},
            {'page_size': '1.5'},
        ):
            resp = self.client.get('/funds/api/records', query_string=params)
            self.assertEqual(resp.status_code, 400, f'Expected 400 for {params}')
            self.assertEqual(resp.get_json()['code'], 1)

    def test_selected_invoice_totals_scoped_to_requested_ids(self):
        class FakeConn:
            def __init__(self):
                self.calls = []

            def execute(self, sql, params=()):
                self.calls.append((sql, list(params)))
                return [(params[0], 500)] if params else []

        conn = FakeConn()
        self.assertEqual(funds.selected_invoice_totals(conn, []), {})
        self.assertEqual(conn.calls, [])
        res = funds.selected_invoice_totals(conn, [11, 22])
        self.assertEqual(res, {11: 500})
        self.assertEqual(len(conn.calls), 1)
        self.assertIn('WHERE record_id IN (?,?)', conn.calls[0][0])
        self.assertEqual(conn.calls[0][1], [11, 22])


if __name__ == '__main__':
    unittest.main()
