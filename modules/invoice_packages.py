"""Project invoice handoffs. A handoff never edits the PDF, owner or payment ledger."""
import hashlib
import io
import json
import re
import sqlite3
import zipfile

from common import now_str
from modules.input_validation import clean_text
from modules.money import format_cents


class Conflict(ValueError):
    """The operator must review the selection again."""


def migrate(db):
    db.executescript("""
        CREATE TABLE IF NOT EXISTS invoice_packages (
            id INTEGER PRIMARY KEY,
            project TEXT NOT NULL, recipient TEXT NOT NULL,
            actor_id INTEGER NOT NULL, actor_name TEXT NOT NULL, created_at TEXT NOT NULL,
            amount_cents TEXT NOT NULL, invoice_count INTEGER NOT NULL, manifest TEXT NOT NULL,
            revoked_at TEXT, revoked_by INTEGER, revoked_name TEXT, reason TEXT
        );
        CREATE TABLE IF NOT EXISTS invoice_package_claims (
            token TEXT PRIMARY KEY, package_id INTEGER NOT NULL REFERENCES invoice_packages(id)
        );
        CREATE INDEX IF NOT EXISTS idx_package_claims ON invoice_package_claims(package_id);
    """)


def tokens(item):
    # A move preserves the logical key. Copies or re-uploads can have a new key.
    if item.get('personal_invoice_key'):
        yield 'key:' + item['personal_invoice_key']
    if item.get('file'):
        # Legacy records can have neither an owner key nor an invoice number.
        yield 'file:' + item['file']
    number = ''.join(str(item.get('invoice_number') or '').split()).upper()
    if number:
        yield 'number:' + number
    if item.get('digest'):
        yield 'pdf:' + item['digest']


def active(db):
    return {row['token']: dict(id=row['id'], project=row['project'], recipient=row['recipient'])
            for row in db.execute("""SELECT c.token, p.id, p.project, p.recipient
                FROM invoice_package_claims c JOIN invoice_packages p ON p.id=c.package_id""")}


def assigned(claims, item):
    return next((claims[key] for key in tokens(item) if key in claims), None)


def revision(item, source_revision):
    # The parsed amount can change after a rescan without metadata edits.
    fields = [source_revision, item['amount_cents'], item['status'], item['submitter_id'],
              item['vendor'], item['date'], item['invoice_number']]
    return hashlib.sha256(json.dumps(fields).encode()).hexdigest()


def validate(data):
    if not isinstance(data, dict):
        raise ValueError('请提交打包信息')
    project = clean_text(data.get('project'), '项目名称', 80, allow_newlines=False)
    recipient = clean_text(data.get('recipient'), '接收人', 64, allow_newlines=False)
    if data.get('confirmed') is not True:
        raise ValueError('请先确认所选发票属于该项目的实际支出')
    selections = data.get('selections')
    if not isinstance(selections, dict) or not 1 <= len(selections) <= 100 or any(
            not key or len(key) > 4096 or not isinstance(value, str) or not re.fullmatch('[a-f0-9]{64}', value)
            for key, value in selections.items()):
        raise ValueError('请选择 1 至 100 张发票并核对版本')
    return project, recipient, selections


def create(db, actor, project, recipient, items):
    claims = active(db)
    taken = set()
    for item in items:
        label = item['invoice_number'] or item['filename']
        previous = assigned(claims, item)
        if previous:
            raise Conflict(f"发票 {label} 已分配给 {previous['project']} · {previous['recipient']}（#{previous['id']}）")
        identifiers = set(tokens(item))
        if taken & identifiers:
            raise Conflict(f'发票 {label} 与本次选择的其他票据重复，请核对票号和原件')
        taken.update(identifiers)
    cents = sum(int(item['amount_cents']) for item in items)
    try:
        with db:
            package_id = db.execute("""INSERT INTO invoice_packages
                (project,recipient,actor_id,actor_name,created_at,amount_cents,invoice_count,manifest)
                VALUES(?,?,?,?,?,?,?,?)""", (project, recipient, actor['id'], actor['name'], now_str(),
                                              str(cents), len(items), json.dumps(items, ensure_ascii=False))).lastrowid
            db.executemany("INSERT INTO invoice_package_claims VALUES(?,?)",
                           [(key, package_id) for key in taken])
    except sqlite3.IntegrityError as exc:
        raise Conflict('已有发票分配给其他项目，请刷新核对') from exc
    return package_id


def revoke(db, actor, package_id, reason):
    reason = clean_text(reason, '撤销原因', 300)
    with db:
        result = db.execute("""UPDATE invoice_packages SET revoked_at=?,revoked_by=?,revoked_name=?,reason=?
                               WHERE id=? AND revoked_at IS NULL""",
                            (now_str(), actor['id'], actor['name'], reason, package_id))
        if not result.rowcount:
            raise Conflict('打包记录不存在或已撤销')
        db.execute('DELETE FROM invoice_package_claims WHERE package_id=?', (package_id,))


def public_record(row):
    result = dict(row)
    manifest = json.loads(result.pop('manifest'))
    result['items'] = [{name: item[name] for name in ('invoice_number', 'date', 'vendor', 'filename', 'amount_cents')}
                       for item in manifest]
    result['amount'] = format_cents(int(result['amount_cents']))
    # Keep downloaded names portable, even if the project contains slashes.
    def safe(value):
        return re.sub(r'[\\/:*?"<>|]', '_', value)[:28].strip(' .') or '项目'
    result['download_name'] = f"{safe(row['project'])}_{safe(row['recipient'])}_{result['amount']}元_{row['id']}.zip"
    return result


def _workbook(package, items):
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill
    from openpyxl.utils import get_column_letter
    from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
    from decimal import Decimal

    book = Workbook()
    sheet = book.active
    sheet.title = '发票明细'
    sheet.freeze_panes = 'B4'
    def line(values):
        sheet.append([ILLEGAL_CHARACTERS_RE.sub('', value) if isinstance(value, str) else value
                      for value in values])
        for cell in sheet[sheet.max_row]:
            if isinstance(cell.value, str):
                cell.data_type = 's'  # Even a value beginning with '=' is plain text.
    def amount(cents):
        value = format_cents(int(cents))
        return Decimal(value) if len(value.replace('.', '')) <= 15 else value
    line(['项目', package['project'], '接收人', package['recipient']])
    line(['批次', package['id'], '生成时间', package['created_at']])
    line(['序号', '开票日期', '发票号码', '供应商', '金额（元）', '原件'])
    for cell in sheet[3]:
        cell.font = Font(bold=True, color='FFFFFF')
        cell.fill = PatternFill('solid', fgColor='176750')
    for i, item in enumerate(items, 1):
        line([i, item['date'], item['invoice_number'], item['vendor'], amount(item['amount_cents']), _pdf_name(i, item)])
    sheet.auto_filter.ref = f'A3:F{len(items)+3}'
    line(['合计', f'{len(items)} 张', '', '', amount(package['amount_cents'])])
    for cell in sheet['E'][3:]:
        cell.number_format = '#,##0.00'
    for i, width in enumerate([10, 28, 28, 42, 20, 40], 1):
        sheet.column_dimensions[get_column_letter(i)].width = width
    buffer = io.BytesIO()
    book.save(buffer)
    return buffer.getvalue()


def _pdf_name(i, item):
    return f"发票原件/{i:03d}_{format_cents(int(item['amount_cents']))}元.pdf"


def write_zip(out, package, items, paths):
    with zipfile.ZipFile(out, 'w', zipfile.ZIP_DEFLATED) as archive:
        for index, (item, path) in enumerate(zip(items, paths, strict=True), 1):
            digest = hashlib.sha256()
            with open(path, 'rb') as source, archive.open(_pdf_name(index, item), 'w') as dest:
                while chunk := source.read(1024 * 256):
                    digest.update(chunk)
                    dest.write(chunk)
            if digest.hexdigest() != item['digest']:
                raise Conflict(f"原件 {item['filename']} 已变化，请核对记录")
        archive.writestr('发票明细表.xlsx', _workbook(package, items))
    out.seek(0)
