"""Periods (2020Q1, 2020M03, 2020, dates) and reading CSV / TSV / XLSX files with the standard library."""
import csv
import datetime
import math
import os
import re
import sys
import xml.etree.ElementTree as ET
import zipfile
from collections import Counter


NAN = float('nan')


NA_STRINGS = {'NA', 'N/A', '#N/A', 'NAN', 'ND', 'NULL', 'NONE', '-', '.', '..',
              '#VALUE!', '#DIV/0!', '#REF!', '#NUM!'}

try:
    csv.field_size_limit(min(sys.maxsize, 2 ** 31 - 1))
except Exception:  # pragma: no cover
    pass


_JUNK = str.maketrans('', '', '$\u20ac\u00a3\u00a5%\u00a0\u2009\u202f \'_')    # currency, %, spaces, 1'234
DECIMAL = [None]       # None = decide per file, or '.' / ',' (the 'decimal separator' option)


def _num(cell, dec='.'):
    """Parse a numeric cell; missing / text -> NaN. Accepts 1,234.5  $1,234  12.5%  (12.5) for -12.5,
    the Unicode minus, and with dec=',' the decimal comma (1.234,5)."""
    if cell is None:
        return NAN
    if isinstance(cell, (int, float)):
        v = float(cell)
        return v if math.isfinite(v) else NAN
    t = str(cell).strip()
    if not t or t.upper() in NA_STRINGS:
        return NAN
    try:
        v = float(t)
        return v if math.isfinite(v) else NAN
    except ValueError:
        pass
    neg = False
    if t[0] == '(' and t[-1] == ')':
        neg, t = True, t[1:-1]
    t = t.replace('\u2212', '-').replace('\u2013', '-').translate(_JUNK)
    if dec == ',':
        t = t.replace('.', '').replace(',', '.')
    else:
        t = t.replace(',', '')
    if t.endswith('-') and t[:-1].replace('.', '', 1).isdigit():
        t = '-' + t[:-1]
    try:
        v = float(t)
    except ValueError:
        return NAN
    if neg:
        v = -abs(v)
    return v if math.isfinite(v) else NAN


_RE_DECCOMMA = re.compile(r'^[(\-\u2212+]?[$\u20ac\u00a3]?(\d{1,3}(\.\d{3})+|\d+),\d+\)?%?$')
_RE_DECDOT = re.compile(r'^[(\-\u2212+]?[$\u20ac\u00a3]?(\d{1,3}(,\d{3})+|\d+)\.\d+\)?%?$')


def decimal_of(grid):
    """'.' or ',': which decimal separator the numbers in this grid use (the option wins when set)."""
    if DECIMAL[0] in ('.', ','):
        return DECIMAL[0]
    com = dot = 0
    for r in grid[:400]:
        for c in r[:60]:
            if isinstance(c, str):
                t = c.strip()
                if _RE_DECCOMMA.match(t) and not re.match(r'^\d{1,3},\d{3}$', t):
                    com += 1
                elif _RE_DECDOT.match(t):
                    dot += 1
    return ',' if com > dot else '.'


def _clean(c):
    return '' if c is None else str(c).strip()


def _isnan(v):
    return v != v


# --------------------------------------------------------------------------
# Periods


# --------------------------------------------------------------------------


MONTHS = {m: i + 1 for i, m in enumerate(
    'JAN FEB MAR APR MAY JUN JUL AUG SEP OCT NOV DEC'.split())}


_RE_Q1 = re.compile(r'^(\d{4})\s*[-\s]?\s*[Qq]\s*([1-4])$')


_RE_Q2 = re.compile(r'^[Qq]([1-4])[\s\-/:]*(\d{4})$')


_RE_M1 = re.compile(r'^(\d{4})\s*[Mm]\s*(\d{1,2})$')


_RE_YM = re.compile(r'^(\d{4})-(\d{1,2})$')


_RE_COLON = re.compile(r'^(\d{4}):(\d{1,2})$')


_RE_ISO = re.compile(r'^(\d{4})[-/](\d{1,2})[-/](\d{1,2})(?:[ T].*)?$')


_RE_US = re.compile(r'^(\d{1,2})/(\d{1,2})/(\d{2,4})(?:\s.*)?$')


_RE_Y = re.compile(r'^(\d{4})\s*[Aa]?$')


_RE_EU = re.compile(r'^(\d{1,2})\.(\d{1,2})\.(\d{2,4})$')          # 31.03.2026
_RE_YSLM = re.compile(r'^(\d{4})/(\d{1,2})$')                        # 2026/03
_RE_QY = re.compile(r'^([1-4])\s*[Qq]\s*[-\s\']?\s*(\d{2}|\d{4})$')     # 1Q26, 1Q2026, 1Q 2026
_RE_Q2Y = re.compile(r'^[Qq]([1-4])[\s\-/:\']*(\d{2})$')               # Q1-26, Q1 '26
_RE_MON = re.compile(r'^([A-Za-z]{3})[a-z]*[\s\-]+(\d{2}|\d{4})$')


def _date_key(y, mo, d):
    try:
        datetime.date(y, mo, d)
    except ValueError:
        return None
    return ((y, 5, mo * 100 + d), '%04d-%02d-%02d' % (y, mo, d))


DAY_FIRST = [False]      # set by the 'dates are day first' option: 03/06/2026 = 3 June


def parse_period(cell, allow_serial=False):
    """Return (sortkey, label) if the cell looks like a date/period, else None."""
    if cell is None:
        return None
    t = str(cell).strip()
    if not t or len(t) > 30:
        return None
    m = _RE_Q1.match(t)
    if m:
        y, q = int(m.group(1)), int(m.group(2))
        return ((y, 2, q), '%dQ%d' % (y, q))
    m = _RE_Q2.match(t)
    if m:
        q, y = int(m.group(1)), int(m.group(2))
        return ((y, 2, q), '%dQ%d' % (y, q))
    m = _RE_QY.match(t) or _RE_Q2Y.match(t)
    if m:
        q, y = int(m.group(1)), int(m.group(2))
        if y < 100:
            y += 2000 if y < 50 else 1900
        return ((y, 2, q), '%dQ%d' % (y, q))
    m = _RE_M1.match(t) or _RE_YM.match(t) or _RE_YSLM.match(t)
    if m:
        y, mo = int(m.group(1)), int(m.group(2))
        if 1 <= mo <= 12:
            return ((y, 3, mo), '%dM%02d' % (y, mo))
        return None
    m = _RE_COLON.match(t)
    if m:
        y, s = int(m.group(1)), int(m.group(2))
        if 1 <= s <= 12:
            return ((y, 4, s), '%d:%d' % (y, s))
        return None
    m = _RE_ISO.match(t)
    if m:
        return _date_key(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    m = _RE_US.match(t)
    if m:
        mo, d, y = int(m.group(1)), int(m.group(2)), int(m.group(3))
        if y < 100:
            y += 2000 if y < 50 else 1900
        if DAY_FIRST[0] or mo > 12:          # 31/03/2026: the day comes first
            mo, d = d, mo
        return _date_key(y, mo, d)
    m = _RE_EU.match(t)
    if m:
        d, mo, y = int(m.group(1)), int(m.group(2)), int(m.group(3))
        if y < 100:
            y += 2000 if y < 50 else 1900
        return _date_key(y, mo, d)
    m = _RE_MON.match(t)
    if m and m.group(1).upper() in MONTHS:
        y = int(m.group(2))
        if y < 100:
            y += 2000 if y < 50 else 1900
        mo = MONTHS[m.group(1).upper()]
        return ((y, 3, mo), '%dM%02d' % (y, mo))
    m = _RE_Y.match(t)
    if m:
        y = int(m.group(1))
        if 1800 <= y <= 2200:
            return ((y, 1, 0), str(y))
        return None
    if allow_serial:  # Excel date serial number (xlsx headers)
        try:
            v = float(t)
        except ValueError:
            return None
        if 15000 < v < 80000 and abs(v - round(v)) < 1e-9:
            d = datetime.date(1899, 12, 30) + datetime.timedelta(days=int(round(v)))
            return _date_key(d.year, d.month, d.day)
    return None


def infer_ppy(keys):
    """Periods per year, used by @PCHY/@PCY."""
    if not keys:
        return 4
    kind = Counter(k[1] for k in keys).most_common(1)[0][0]
    if kind == 2:
        return 4
    if kind == 3:
        return 12
    if kind == 1:
        return 1
    if kind == 4:
        return 12 if max(k[2] for k in keys if k[1] == 4) > 4 else 4
    ds = sorted(datetime.date(k[0], k[2] // 100, k[2] % 100) for k in keys if k[1] == 5)
    if len(ds) < 2:
        return 4
    gaps = sorted((b - a).days for a, b in zip(ds, ds[1:]))
    g = gaps[len(gaps) // 2]
    if g < 45:
        return 12
    if g < 200:
        return 4
    return 1


# --------------------------------------------------------------------------
# Reading files (CSV / TSV / XLSX) with the standard library


# --------------------------------------------------------------------------


_NS = '{http://schemas.openxmlformats.org/spreadsheetml/2006/main}'


_RNS = '{http://schemas.openxmlformats.org/officeDocument/2006/relationships}'


def _col_index(ref):
    n = 0
    for ch in ref:
        if ch.isalpha():
            n = n * 26 + (ord(ch.upper()) - 64)
        else:
            break
    return n - 1


def read_xlsx(path, sheet=None):
    """Minimal .xlsx reader (zipfile + xml). Returns list of rows of strings."""
    with zipfile.ZipFile(path) as z:
        names = set(z.namelist())
        shared = []
        if 'xl/sharedStrings.xml' in names:
            for _, el in ET.iterparse(z.open('xl/sharedStrings.xml')):
                if el.tag == _NS + 'si':
                    shared.append(''.join(t.text or '' for t in el.iter(_NS + 't')))
                    el.clear()
        wb = ET.fromstring(z.read('xl/workbook.xml'))
        rels = ET.fromstring(z.read('xl/_rels/workbook.xml.rels'))
        relmap = {r.get('Id'): r.get('Target') for r in rels}
        sheets = []
        for s in wb.iter(_NS + 'sheet'):
            tgt = (relmap.get(s.get(_RNS + 'id')) or '').lstrip('/')
            if not tgt.startswith('xl/'):
                tgt = 'xl/' + tgt
            sheets.append((s.get('name'), tgt))
        if not sheets:
            raise ValueError('%s: no worksheets found' % path)
        target = sheets[0][1]
        if sheet is not None:
            found = None
            for i, (nm, tg) in enumerate(sheets):
                if nm.lower() == str(sheet).lower() or str(i + 1) == str(sheet):
                    found = tg
            if not found:
                raise ValueError('%s: sheet %r not found; sheets are %s'
                                 % (path, sheet, [s[0] for s in sheets]))
            target = found
        grid = []
        for _, el in ET.iterparse(z.open(target)):
            if el.tag != _NS + 'row':
                continue
            row = []
            for c in el.findall(_NS + 'c'):
                ref = c.get('r')
                j = _col_index(ref) if ref else len(row)
                t = c.get('t')
                val = ''
                if t == 's':
                    v = c.find(_NS + 'v')
                    if v is not None and v.text is not None:
                        val = shared[int(v.text)]
                elif t == 'inlineStr':
                    is_ = c.find(_NS + 'is')
                    if is_ is not None:
                        val = ''.join(x.text or '' for x in is_.iter(_NS + 't'))
                else:
                    v = c.find(_NS + 'v')
                    if v is not None and v.text is not None:
                        val = v.text
                        if t not in ('str', 'e', 'b'):
                            try:
                                f = float(val)
                                val = str(int(f)) if f.is_integer() and abs(f) < 1e15 else repr(f)
                            except ValueError:
                                pass
                if j >= len(row):
                    row.extend([''] * (j - len(row) + 1))
                row[j] = val
            r = el.get('r')
            ri = int(r) - 1 if r else len(grid)
            while len(grid) < ri:
                grid.append([])
            grid.append(row)
            el.clear()
    return grid


def xlsx_sheets(path):
    """Names of the worksheets of an .xlsx file, in order."""
    with zipfile.ZipFile(path) as z:
        wb = ET.fromstring(z.read('xl/workbook.xml'))
        return [s.get('name') for s in wb.iter(_NS + 'sheet')]


def read_grid(path, sheet=None):
    """Return (rows, is_xlsx)."""
    ext = os.path.splitext(path)[1].lower()
    if ext in ('.xlsx', '.xlsm'):
        return read_xlsx(path, sheet), True
    if ext == '.xls':
        raise SystemExit('%s: old .xls format is not supported - save it as .xlsx or .csv' % path)
    with open(path, 'r', encoding='utf-8-sig', errors='replace', newline='') as f:
        sample = f.read(65536)
        f.seek(0)
        delim = _delimiter(sample, ext)
        return [row for row in csv.reader(f, delimiter=delim)], False


def _delimiter(sample, ext):
    """The column separator: the one that splits the first lines most consistently into the most columns."""
    if DELIM[0]:
        return DELIM[0]
    lines = [ln for ln in sample.splitlines()[:60] if ln.strip()]
    if lines and len(sample) >= 65536:
        lines = lines[:-1]                          # the last line may be cut
    best, score = ('\t' if ext in ('.tsv', '.tab') else ','), -1.0
    for d in (('\t', ',', ';', '|') if ext in ('.tsv', '.tab') else (',', ';', '\t', '|')):
        try:
            counts = [len(r) for r in csv.reader(lines, delimiter=d)]
        except csv.Error:
            continue
        if not counts:
            continue
        common = max(set(counts), key=counts.count)
        if common < 2:
            continue
        sc = common * counts.count(common) / len(counts)
        if sc > score:
            best, score = d, sc
    return best


DELIM = [None]          # None = guess, or the 'column separator' option
