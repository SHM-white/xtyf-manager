"""Real HTTP, SQLite, ZIP and workbook checks using disposable invoice files."""
import io
import itertools
import os
from pathlib import Path
import random
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch
from uuid import uuid4
from zipfile import ZipFile

from openpyxl import load_workbook
from test_tasks import app_module
from modules import invoices
from modules.invoice_matching import suggest


class Suggestions(unittest.TestCase):
    def test_compare_with_exhaustive_search(self):
        rng = random.Random(43)
        for _ in range(100):
            values = [rng.randrange(1, 75) for _ in range(10)]
            target = rng.randrange(1, 250)
            rows = [dict(id=i, amount_cents=str(n)) for i, n in enumerate(values)]
            result = suggest(rows, target)
            expected = max(s for combo in itertools.product((True, False), repeat=len(values))
                           if (s := sum(itertools.compress(values, combo))) <= target)
            self.assertEqual(sum(int(r['amount_cents']) for r in result), expected)
            self.assertEqual(len(result), len(set(r['id'] for r in result)))

    def test_huge_amount_and_count_bounds(self):
        rows = [dict(amount_cents='1') for _ in range(220)]
        self.assertEqual(len(suggest(rows, 2**63-1)), 100)
        self.assertEqual(len(suggest(rows, 200)), 100)
        self.assertEqual(suggest(rows, 0), [])


class ProjectPackages(unittest.TestCase):
    url = '/invoices/api/packages'

    def login(self):
        client = app_module.app.test_client()
        self.assertTrue(client.post('/login', json=dict(username='admin', password='ci-test-password-only')).get_json()['ok'])
        return client

    def setUp(self):
        self.client = self.login()
        binding = patch.dict(os.environ, INVOICE_CORRECTOR_MEMBER_ID='1')
        binding.start()
        self.addCleanup(binding.stop)
        self.marker = uuid4().hex[:12]
        self.pdfs = {}

    def invoice(self, amount, status='未报销', number=None, pdf=None):
        pdf = pdf or (b'%PDF-1.4\n% ' + uuid4().hex.encode() + b'\n%%EOF')
        upload = self.client.post('/invoices/api/upload', data={'file': (io.BytesIO(pdf), 'test.pdf')}).get_json()
        response = self.client.post('/invoices/api/upload/confirm', json=dict(
            tmp_path=upload['tmp_path'], month='2026.12', date='2026-12-01', amount=amount,
            submitter_id=1, allow_duplicate=True, status=status, notes=self.marker,
            vendor='=1+2', invoice_number=number or uuid4().hex))
        self.assertEqual(response.status_code, 200, response.get_json())
        key = response.get_json()['rel_path']
        self.pdfs[key] = pdf
        return key

    def listing(self, **query):
        return self.client.get('/invoices/api/invoices', query_string=dict(search=self.marker, **query))

    def payload(self, *ids):
        rows = self.listing().get_json()['data']
        selected = {row['id']:row['package_revision'] for row in rows if row['id'] in ids}
        self.assertEqual(len(selected), len(ids))
        return dict(project='项目/A', recipient='=2+3', selections=selected, confirmed=True)

    def create(self, data):
        response = self.client.post(self.url, json=data)
        self.assertEqual(response.status_code, 200, response.get_json())
        return response.get_json()['data']

    def test_filtered_selection_real_archive_history_and_revocation(self):
        number = '00000000000000001234'
        a = self.invoice('10.07', number=number)
        b = self.invoice('20.11')
        self.invoice('28.00')
        self.invoice('30.18', '已报销')
        self.invoice('30.18', '正在报销')
        response = self.listing(package_budget='30.18', per_page=1, page=4)
        self.assertEqual({row['id'] for row in response.get_json()['data']}, {a, b})
        info = self.payload(a, b)
        before = invoices.load_meta()
        record = self.create(info)
        self.assertEqual(record['amount'], '30.18')
        self.assertEqual(record['invoice_count'], 2)
        self.assertNotIn('/', record['download_name'])
        self.assertNotIn('digest', str(record))
        self.assertNotIn('personal_invoice_key', str(record))
        package = f"{self.url}/{record['id']}"
        with self.client.get(package+'/download') as response:
            self.assertEqual(response.status_code, 200)
            with ZipFile(io.BytesIO(response.data)) as archive:
                self.assertEqual(len(archive.namelist()), 3)
                self.assertCountEqual([archive.read(name) for name in archive.namelist() if name.endswith('.pdf')],
                                      [self.pdfs[a], self.pdfs[b]])
                book = load_workbook(io.BytesIO(archive.read('发票明细表.xlsx')))
                sheet = book.active
                self.assertEqual(sheet['D1'].value, '=2+3')
                self.assertEqual(sheet['D1'].data_type, 's')
                self.assertEqual(sheet['D4'].data_type, 's')
                self.assertIn(number, [sheet['C4'].value, sheet['C5'].value])
                self.assertEqual(sheet['E6'].value, 30.18)
                book.close()
        self.assertEqual(invoices.load_meta(), before)
        self.assertEqual(self.client.post(self.url, json=info).status_code, 409)
        # A stale preflight cannot bypass the unique database claims or leave
        # a second package behind when the insert rolls back.
        with patch.object(invoices.invoice_packages, 'active', return_value={}):
            self.assertEqual(self.client.post(self.url, json=info).status_code, 409)
        self.assertEqual(self.client.get(self.url).get_json()['data'][0]['id'], record['id'])
        self.assertEqual(self.listing(package_budget='30.18').get_json()['data'][0]['amount'], '28.00')
        assigned = [row for row in self.listing().get_json()['data'] if row['assignment']]
        self.assertEqual(len(assigned), 2)
        self.assertEqual(self.client.post(package+'/revoke', json={'reason':''}).status_code, 400)
        self.assertEqual(self.client.post(package+'/revoke', json={'reason':'项目填错'}).status_code, 200)
        self.assertEqual(self.client.get(package+'/download').status_code, 409)
        self.assertEqual(self.client.post(package+'/revoke', json={'reason':'再次撤销'}).status_code, 409)
        history = self.client.get(self.url).get_json()['data'][0]
        self.assertEqual(history['reason'], '项目填错')
        self.assertNotEqual(self.create(info)['id'], record['id'])

    def test_privilege_is_required_for_each_operation(self):
        key = self.invoice('15.73')
        data = self.payload(key)
        package = self.create(data)
        path = self.url+'/'+str(package['id'])
        with patch.dict(os.environ, INVOICE_CORRECTOR_MEMBER_ID='99'):
            self.assertEqual(self.client.get(self.url).status_code, 403)
            self.assertEqual(self.client.get(path+'/download').status_code, 403)
            self.assertEqual(self.client.post(path+'/revoke', json=dict(reason='test')).status_code, 403)
            self.assertEqual(self.client.post(self.url, json=data).status_code, 403)
            self.assertEqual(self.listing(package_budget='100').status_code, 403)
            self.assertNotIn('assignment', self.listing().get_json()['data'][0])
            self.assertNotIn('id="packageOpen"', self.client.get('/invoices/').get_data(as_text=True))
        self.assertEqual(self.listing(package_budget='100', scope='mine').status_code, 403)
        self.assertNotIn('assignment', self.listing(scope='mine').get_json()['data'][0])

    def test_stale_missing_invalid_and_changed_files_do_not_allocate(self):
        key = self.invoice('10.00')
        paid = self.invoice('20.00', '已报销')
        pending = self.invoice('30.00', '正在报销')
        data = self.payload(key)
        self.assertEqual(self.client.post(self.url, json=[]).status_code, 400)
        for fields in [dict(project=' '), dict(recipient=''), dict(confirmed=False), dict(selections={}),
                       dict(selections={str(i):'f'*64 for i in range(101)})]:
            self.assertEqual(self.client.post(self.url, json={**data, **fields}).status_code, 400)
        for fields in [self.payload(key, paid), self.payload(key, pending), dict(selections={'../a.pdf':'0'*64})]:
            self.assertEqual(self.client.post(self.url, json={**data, **fields}).status_code, 409)
        self.assertEqual(self.client.post('/invoices/api/invoice/update', json=dict(id=key,notes=self.marker+'x')).status_code, 200)
        self.assertEqual(self.client.post(self.url, json=data).status_code, 409)
        record = self.create(self.payload(key))
        pdf = Path(invoices._active_pdf_path(key))
        stamp = pdf.stat()
        pdf.write_bytes(self.pdfs[key].replace(b'%PDF-1.4', b'%PDF-1.7'))
        os.utime(pdf, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
        self.assertEqual(invoices._file_stamp(pdf), (stamp.st_ino, stamp.st_size, stamp.st_mtime_ns))
        response = self.client.get(f"{self.url}/{record['id']}/download")
        self.assertEqual(response.status_code, 409)
        self.assertIn('原件', response.get_json()['error'])
        with pdf.open('ab') as fp:
            fp.write(b'\n% changed')
        self.assertEqual(self.client.get(f"{self.url}/{record['id']}/download").status_code, 409)
        self.assertEqual(self.listing(package_budget='-1').status_code, 400)

    def test_duplicate_copies_and_invoice_numbers_block_whole_package(self):
        number = uuid4().hex
        key = self.invoice('88.00', number=number)
        copy = self.invoice('88.00', pdf=self.pdfs[key])
        other = self.invoice('88.00', number=number)
        for repeated in (copy, other):
            self.assertEqual(self.client.post(self.url, json=self.payload(key, repeated)).status_code, 409)
        self.create(self.payload(key))
        for repeated in (copy, other):
            self.assertEqual(self.client.post(self.url, json=self.payload(repeated)).status_code, 409)

    def test_concurrent_packages_only_one_claims_an_invoice(self):
        key = self.invoice('12.34')
        data = self.payload(key)
        clients = [self.client, self.login()]
        with ThreadPoolExecutor(2) as executor:
            results = list(executor.map(lambda c:c.post(self.url, json=data).status_code, clients))
        self.assertCountEqual(results, [200,409])

    def test_legacy_without_owner_or_number_is_not_recommended_twice(self):
        folder = Path(invoices.BASE_DIR) / '历史票据'
        folder.mkdir(exist_ok=True)
        pdf = folder / f'{self.marker}-66.33元-器材.pdf'
        pdf.write_bytes(b'%PDF-1.4\n% ' + self.marker.encode() + b'\n%%EOF')
        self.assertEqual(self.client.post('/invoices/api/refresh', json={}).status_code, 200)
        row = self.listing(package_budget='66.33').get_json()['data'][0]
        self.assertFalse(row['submitter_id'])
        self.assertFalse(row['invoice_number'])
        package = self.create(self.payload(row['id']))
        self.assertEqual(self.listing(package_budget='66.33').get_json()['data'], [])
        self.assertEqual(self.listing().get_json()['data'][0]['assignment']['id'], package['id'])

    def test_first_funds_lookup_does_not_invalidate_legacy_selection_or_download(self):
        assigned = self.invoice('19.02')
        selected = self.invoice('23.88')
        meta = invoices.load_meta()
        for key in (assigned, selected):
            meta[key].pop('personal_invoice_key')
        invoices.save_meta(meta)
        record = self.create(self.payload(assigned))
        pending = self.payload(selected)
        self.assertEqual(self.client.get('/funds/api/application-invoices').status_code, 200)
        for key in (assigned, selected):
            self.assertIn('personal_invoice_key', invoices.load_meta()[key])
        with self.client.get(f"{self.url}/{record['id']}/download") as response:
            self.assertEqual(response.status_code, 200)
        self.assertEqual(self.create(pending)['amount'], '23.88')
        self.assertEqual(self.client.post(self.url, json=self.payload(assigned)).status_code, 409)

    def test_hundred_invoice_zip_retries_and_audits_without_extra_assignments(self):
        self.addCleanup(self.client.post, '/invoices/api/refresh', json={})
        folder = Path(self.enterContext(tempfile.TemporaryDirectory(dir=invoices.BASE_DIR, prefix='项目批次')))
        for index in range(101):
            pdf = folder / f'{self.marker}-{index:03d}-1.01元-原件.pdf'
            pdf.write_bytes(f'%PDF-1.4\n% {self.marker}-{index}\n%%EOF'.encode())
        self.assertEqual(self.client.post('/invoices/api/refresh', json={}).status_code, 200)
        rows = [row for page in (1, 2, 3) for row in self.listing(page=page).get_json()['data']]
        self.assertEqual(len(rows), 101)
        selected = {row['id']:row['package_revision'] for row in rows}
        data = dict(project='整批明细', recipient='测试接收人', selections=selected, confirmed=True)
        self.assertEqual(self.client.post(self.url, json=data).status_code, 400)
        omitted = rows[-1]['id']
        del selected[omitted]
        record = self.create(data)
        self.assertEqual(record['amount'], '101.00')
        self.assertEqual(record['invoice_count'], 100)
        path = f"{self.url}/{record['id']}/download"
        for _ in range(2):
            with self.client.get(path) as response, ZipFile(io.BytesIO(response.data)) as archive:
                self.assertEqual(len(archive.namelist()), 101)
                self.assertIsNone(archive.testzip())
                self.assertNotIn(Path(invoices.BASE_DIR, omitted).read_bytes(),
                                 [archive.read(n) for n in archive.namelist() if n.endswith('.pdf')])
                book = load_workbook(io.BytesIO(archive.read('发票明细表.xlsx')))
                self.assertEqual(book.active['E104'].value, 101)
                self.assertEqual(book.active['F103'].value, '发票原件/100_1.01元.pdf')
                book.close()
        with app_module.app.app_context():
            db = invoices.get_db()
            self.assertEqual(db.execute("SELECT COUNT(*) FROM invoice_packages WHERE project='整批明细'").fetchone()[0], 1)
            self.assertEqual(db.execute("""SELECT COUNT(*) FROM security_audit
                WHERE action='invoices.api_package_download' AND target=? AND outcome='success'""",
                (path,)).fetchone()[0], 2)

    def test_active_assignment_survives_status_move_and_repeated_migration(self):
        key = self.invoice('16.01')
        info = self.create(self.payload(key))
        with app_module.app.app_context():
            invoices.invoice_packages.migrate(invoices.get_db())
        for status in ['正在报销', '未报销']:
            response = self.client.post('/invoices/api/invoice/update', json=dict(id=key, status=status))
            self.assertEqual(response.status_code, 200)
            key = response.get_json()['id']
            self.assertEqual(self.listing().get_json()['data'][0]['assignment']['id'], info['id'])
        self.assertEqual(self.client.post(self.url, json=self.payload(key)).status_code, 409)
