"""Dirty-input fuzz test for the app pipeline: python tests/fuzz_inputs.py [N] [seed]

Takes the demo models (loan and macro), writes their data and equations back out in many messy ways, and runs
the whole app pipeline on each version: load, equation check, ranking, one variable, why-did-it-move,
what-a-driver-moves. Every run must end either with results or with a clear message to the user; a crash
(an unexpected Python error) is a failure. When the mess is only cosmetic (layout, date style, number format,
junk rows, encodings, ...) the results must be the same as with the clean files.

Writes tests/fuzz_report.csv with one row per run.
"""
import csv
import io
import os
import random
import shutil
import sys
import tempfile
import time
import traceback
import zipfile
from xml.sax.saxutils import escape

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from engine.data import load_scenario  # noqa: E402

NAN = float('nan')
DEMOS = {
    'loan': dict(a='demos/loan/base.csv', b='demos/loan/adverse.csv', eq='demos/loan/equations.txt',
                 funcs=['YOY(X) = X / X(-4) - 1'], results='LTD, DEPOSITS, COMMERCIAL', drivers='',
                 driver='GDP', look='MORTGAGE'),
    'macro': dict(a='demos/macro/baseline.csv', b='demos/macro/alt_scenario.xlsx', eq='demos/macro/equations.txt',
                  funcs=[], results='FGDP$.IUSA, FHPI.IOH, FHPI.ICA', drivers='', driver='FRFED', look='FHPI.IOH'),
}


# ------------------------------------------------------------------ the table, read from the clean demo
def table(path):
    sc = load_scenario([os.path.join(ROOT, path)], 'x')
    keys = sorted(sc.keys)
    labels = [sc.keys[k] for k in keys]
    series = {}
    for n in sc.series:
        bid, arr = sc.series[n]
        blk = sc.blocks[bid]
        pos = {k: i for i, k in enumerate(blk)}
        series[n] = [arr[pos[k]] if k in pos else NAN for k in keys]
    return {'periods': labels, 'series': series, 'desc': dict(sc.desc)}


# ------------------------------------------------------------------ how periods can be written
def q_parts(lab):
    y, q = int(lab[:4]), int(lab[-1])
    return y, q


DATE_STYLES = {
    'q': lambda y, q: '%dQ%d' % (y, q),
    'q_space': lambda y, q: '%d Q%d' % (y, q),
    'q_first': lambda y, q: 'Q%d %d' % (q, y),
    'q_dash': lambda y, q: '%d-Q%d' % (y, q),
    'colon': lambda y, q: '%d:%d' % (y, q),
    'iso_end': lambda y, q: '%d-%02d-%02d' % (y, 3 * q, [31, 30, 30, 31][q - 1]),
    'iso_start': lambda y, q: '%d-%02d-01' % (y, 3 * q - 2),
    'us_end': lambda y, q: '%d/%d/%d' % (3 * q, [31, 30, 30, 31][q - 1], y),
    'mon_yyyy': lambda y, q: '%s-%d' % (['Mar', 'Jun', 'Sep', 'Dec'][q - 1], y),
    'mon_yy': lambda y, q: '%s-%02d' % (['Mar', 'Jun', 'Sep', 'Dec'][q - 1], y % 100),
    'datetime': lambda y, q: '%d-%02d-%02d 00:00:00' % (y, 3 * q, [31, 30, 30, 31][q - 1]),
    'eu_end': lambda y, q: '%02d.%02d.%d' % ([31, 30, 30, 31][q - 1], 3 * q, y),
    'slash_ym': lambda y, q: '%d/%02d' % (y, 3 * q),
    'eu_slash_end': lambda y, q: '%02d/%02d/%d' % ([31, 30, 30, 31][q - 1], 3 * q, y),
    'eu_slash_start': lambda y, q: '01/%02d/%d' % (3 * q - 2, y),
    'q_yy': lambda y, q: '%dQ%02d' % (q, y % 100),
}


# ------------------------------------------------------------------ how numbers can be written
def fmt_plain(v):
    return repr(v)


def fmt_sci(v):
    return '%.17E' % v


def fmt_thousands(v):
    s = '{:,.12f}'.format(v).rstrip('0').rstrip('.')
    return s


def fmt_paren_neg(v):
    return '(%s)' % repr(-v) if v < 0 else repr(v)


def fmt_spaces(v):
    return '  %r ' % v


def fmt_unicode_minus(v):
    return repr(v).replace('-', '\u2212')


def fmt_dollar(v):
    return ('-$%r' % -v) if v < 0 else '$%r' % v


def fmt_decimal_comma(v):
    return repr(v).replace('.', ',')


NUMS = {'plain': fmt_plain, 'sci': fmt_sci, 'thousands': fmt_thousands, 'paren_neg': fmt_paren_neg,
        'spaces': fmt_spaces, 'unicode_minus': fmt_unicode_minus, 'dollar': fmt_dollar}
MISSING = ['', 'NA', '#N/A', 'n/a', '-', '..', 'null', 'NaN', 'nan', '#VALUE!', 'missing', '--', 'N.A.', ' ']


# ------------------------------------------------------------------ the mess
COSMETIC = ['date_style', 'num_format', 'missing_code', 'title_rows', 'blank_rows_cols', 'footnotes', 'units_row',
            'shuffle_rows', 'shuffle_cols', 'bom', 'crlf', 'latin1', 'semicolon', 'tab', 'decimal_comma',
            'name_case_space', 'quoted', 'trailing_commas', 'layout_transposed', 'layout_long', 'xlsx',
            'xlsx_sheets', 'xlsx_serial', 'empty_series', 'dup_identical']
DESTRUCTIVE = ['b_shorter', 'b_missing_series', 'a_extra_series', 'holes', 'text_in_numbers', 'dup_conflict',
               'b_starts_earlier', 'round_2dp', 'dup_period_rows']
EQ_MESS = ['eq_crlf', 'eq_tabs', 'eq_unicode', 'eq_lower', 'eq_comments', 'eq_bom', 'eq_latin1', 'eq_blank',
           'eq_unknown_var', 'eq_syntax_error', 'eq_dup', 'eq_continuation', 'eq_spaces_in_lags']


def choose(rng, k_cos=4, p_destr=0.35, p_eq=0.6):
    ops = rng.sample(COSMETIC, k=rng.randint(1, k_cos))
    if rng.random() < p_destr:
        ops.append(rng.choice(DESTRUCTIVE))
    if rng.random() < p_eq:
        ops += rng.sample(EQ_MESS, k=rng.randint(1, 3))
    # combinations that cannot both apply
    if 'layout_long' in ops and 'layout_transposed' in ops:
        ops.remove('layout_transposed')
    if 'decimal_comma' in ops and 'semicolon' not in ops and 'tab' not in ops:
        ops.append('semicolon')
    if any(o.startswith('xlsx') for o in ops):
        for o in ('bom', 'crlf', 'latin1', 'semicolon', 'tab', 'decimal_comma', 'quoted', 'trailing_commas'):
            if o in ops:
                ops.remove(o)
        if 'xlsx' not in ops:
            ops.append('xlsx')
    if 'eq_latin1' in ops and 'eq_unicode' in ops:      # Latin-1 cannot hold those characters
        ops.remove('eq_unicode')
    if 'xlsx_serial' in ops and 'date_style' in ops:
        ops.remove('date_style')
    return ops


def mess_table(t, ops, rng, which):
    """Change the table itself (the destructive ops, and the cosmetic ones that act on names / rows)."""
    t = {'periods': list(t['periods']), 'series': {k: list(v) for k, v in t['series'].items()},
         'desc': dict(t['desc'])}
    names = sorted(t['series'])
    if which == 'b' and 'b_shorter' in ops:
        cut = len(t['periods']) - 3
        t['periods'] = t['periods'][:cut]
        t['series'] = {k: v[:cut] for k, v in t['series'].items()}
    if which == 'b' and 'b_starts_earlier' in ops:
        y, q = q_parts(t['periods'][0])
        extra = []
        for _ in range(4):
            q -= 1
            if q == 0:
                y, q = y - 1, 4
            extra.insert(0, '%dQ%d' % (y, q))
        t['periods'] = extra + t['periods']
        t['series'] = {k: [NAN] * 4 + v for k, v in t['series'].items()}
    if which == 'b' and 'b_missing_series' in ops:
        for k in rng.sample(names, k=max(1, len(names) // 20)):
            t['series'].pop(k, None)
    if which == 'a' and 'a_extra_series' in ops:
        t['series']['EXTRA_ONLY_IN_A'] = [1.0 + i for i in range(len(t['periods']))]
    if 'holes' in ops:
        for k in rng.sample(names, k=max(1, len(names) // 10)):
            if k in t['series']:
                v = t['series'][k]
                for _ in range(3):
                    v[rng.randrange(len(v))] = NAN
    if 'round_2dp' in ops:
        t['series'] = {k: [round(x, 2) if x == x else x for x in v] for k, v in t['series'].items()}
    if 'empty_series' in ops:
        t['series']['EMPTY_SERIES'] = [NAN] * len(t['periods'])
    t['ops'] = ops
    return t


def cell_num(v, ops, rng, numf):
    if v != v:
        return rng.choice(MISSING) if 'missing_code' in ops else ''
    if 'text_in_numbers' in ops and rng.random() < 0.002:
        return 'see note'
    if 'decimal_comma' in ops:
        return fmt_decimal_comma(v)
    return numf(v)


def write_table(t, path_base, ops, rng):
    """Write the table as a file; returns the path."""
    numf = NUMS[rng.choice(list(NUMS))] if 'num_format' in ops else fmt_plain
    if 'decimal_comma' in ops:
        numf = fmt_decimal_comma
    style = DATE_STYLES[rng.choice(list(DATE_STYLES))] if 'date_style' in ops else DATE_STYLES['q']
    per = [style(*q_parts(p)) for p in t['periods']]
    names = sorted(t['series'])
    if 'shuffle_cols' in ops:
        rng.shuffle(names)
    shown = {n: n for n in names}
    if 'name_case_space' in ops:
        shown = {n: (' ' + n.lower() + '  ') if rng.random() < 0.5 else n.lower() for n in names}
    rows = list(range(len(per)))
    if 'shuffle_rows' in ops:
        rng.shuffle(rows)
    dup_rows = 'dup_period_rows' in ops
    grid = []
    if 'title_rows' in ops:
        grid += [['Scenario export - %s' % path_base], ['Generated 2026-12-30, units as noted'], []]
    if 'layout_long' in ops:
        grid.append(['series', 'date', 'value'])
        for n in names:
            for i in rows:
                grid.append([shown[n], per[i], cell_num(t['series'][n][i], ops, rng, numf)])
    elif 'layout_transposed' in ops:
        grid.append(['Mnemonic', 'Description'] + [per[i] for i in rows])
        for n in names:
            grid.append([shown[n], t['desc'].get(n, '')] + [cell_num(t['series'][n][i], ops, rng, numf) for i in rows])
            if 'dup_identical' in ops and n == names[0]:
                grid.append(list(grid[-1]))
            if 'dup_conflict' in ops and n == names[1]:
                grid.append([shown[n], 'second copy'] + ['999' for _ in rows])
    else:
        hdr = ['date'] + [shown[n] for n in names]
        grid.append(hdr)
        if 'units_row' in ops:
            grid.append(['units'] + ['$ millions' for _ in names])
        for i in rows:
            grid.append([per[i]] + [cell_num(t['series'][n][i], ops, rng, numf) for n in names])
            if dup_rows and i == rows[len(rows) // 2]:
                grid.append(list(grid[-1]))
        if 'dup_identical' in ops:
            for r in grid[(3 if 'title_rows' in ops else 0):]:
                r.append(r[1] if len(r) > 1 else '')
            grid[(3 if 'title_rows' in ops else 0)][-1] = hdr[1]
        if 'dup_conflict' in ops:
            k = (3 if 'title_rows' in ops else 0)
            for j, r in enumerate(grid[k:]):
                r.append(hdr[2] if j == 0 else ('999' if j > (1 if 'units_row' in ops else 0) else 'x'))
    if 'blank_rows_cols' in ops:
        grid = [[''] + r for r in grid]
        for k in sorted(rng.sample(range(2, len(grid)), k=min(3, len(grid) - 2)), reverse=True):
            grid.insert(k, [])
    if 'footnotes' in ops:
        grid += [[], ['Source: model run, preliminary'], ['Note: values in $ millions; rates in %']]
    if any(o.startswith('xlsx') for o in ops):
        p = path_base + '.xlsx'
        sheets = [('Data', grid)]
        if 'xlsx_sheets' in ops and 'layout_long' not in ops and 'layout_transposed' not in ops and len(names) > 4:
            h = next(i for i, r in enumerate(grid) if r and any(str(c).strip() for c in r))
            half = len(grid[h]) // 2
            left = [r[:half] for r in grid]
            right = [[r[0] if r else ''] + r[half:] if r else [] for r in grid]
            if 'blank_rows_cols' in ops:
                right = [([r[0], r[1]] + r[half:]) if len(r) > 1 else r for r in grid]
            sheets = [('Notes', [['This workbook has the scenario data on two sheets']]), ('Data1', left),
                      ('Data2', right)]
        write_xlsx(p, sheets, serial='xlsx_serial' in ops, t=t)
        return p
    delim = ';' if 'semicolon' in ops else ('\t' if 'tab' in ops else ',')
    f = io.StringIO()
    w = csv.writer(f, delimiter=delim, quoting=csv.QUOTE_ALL if 'quoted' in ops else csv.QUOTE_MINIMAL,
                   lineterminator='\r\n' if 'crlf' in ops else '\n')
    for r in grid:
        w.writerow(r + ([''] if 'trailing_commas' in ops else []))
    text = f.getvalue()
    p = path_base + ('.tsv' if 'tab' in ops and rng.random() < 0.5 else '.csv')
    enc = 'latin-1' if 'latin1' in ops else 'utf-8'
    if 'latin1' in ops:
        text = text.replace('date', 'Date (trimestre \u00e9tudi\u00e9)', 1) if 'layout_long' not in ops else text
        text = text.encode('latin-1', errors='replace').decode('latin-1')
    with open(p, 'w', encoding=enc, newline='') as fh:
        if 'bom' in ops and enc == 'utf-8':
            fh.write('\ufeff')
        fh.write(text)
    return p


def _col(j):
    s = ''
    j += 1
    while j:
        j, r = divmod(j - 1, 26)
        s = chr(65 + r) + s
    return s


def write_xlsx(path, sheets, serial=False, t=None):
    """A minimal .xlsx (inline strings, numbers as numbers; with serial=True the periods are Excel dates)."""
    import datetime
    base = datetime.date(1899, 12, 30)

    def serial_of(lab):
        try:
            y, q = q_parts(lab)
        except (ValueError, IndexError):
            return None
        d = datetime.date(y, 3 * q, [31, 30, 30, 31][q - 1])
        return (d - base).days

    def cell(ref, v):
        if isinstance(v, float) or (isinstance(v, str) and _isnum(v)):
            return '<c r="%s"><v>%s</v></c>' % (ref, repr(float(v)) if isinstance(v, str) else repr(v))
        if serial and isinstance(v, str) and len(v) == 6 and v[4] == 'Q':
            s = serial_of(v)
            if s is not None:
                return '<c r="%s" s="1"><v>%d</v></c>' % (ref, s)
        return '<c r="%s" t="inlineStr"><is><t xml:space="preserve">%s</t></is></c>' % (ref, escape(str(v)))
    z = zipfile.ZipFile(path, 'w', zipfile.ZIP_DEFLATED)
    z.writestr('[Content_Types].xml', '<?xml version="1.0" encoding="UTF-8"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/><Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/><Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>' + ''.join('<Override PartName="/xl/worksheets/sheet%d.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>' % (i + 1) for i in range(len(sheets))) + '</Types>')
    z.writestr('_rels/.rels', '<?xml version="1.0" encoding="UTF-8"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/></Relationships>')
    z.writestr('xl/workbook.xml', '<?xml version="1.0" encoding="UTF-8"?><workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets>' + ''.join('<sheet name="%s" sheetId="%d" r:id="rId%d"/>' % (escape(nm), i + 1, i + 1) for i, (nm, _) in enumerate(sheets)) + '</sheets></workbook>')
    z.writestr('xl/_rels/workbook.xml.rels', '<?xml version="1.0" encoding="UTF-8"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">' + ''.join('<Relationship Id="rId%d" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet%d.xml"/>' % (i + 1, i + 1) for i in range(len(sheets))) + '<Relationship Id="rId%d" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/></Relationships>' % (len(sheets) + 1))
    z.writestr('xl/styles.xml', '<?xml version="1.0" encoding="UTF-8"?><styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><numFmts count="1"><numFmt numFmtId="164" formatCode="yyyy-mm-dd"/></numFmts><fonts count="1"><font/></fonts><fills count="1"><fill/></fills><borders count="1"><border/></borders><cellStyleXfs count="1"><xf/></cellStyleXfs><cellXfs count="2"><xf numFmtId="0"/><xf numFmtId="164" applyNumberFormat="1"/></cellXfs></styleSheet>')
    for i, (_, grid) in enumerate(sheets):
        rows = []
        for r, row in enumerate(grid):
            cells = ''.join(cell('%s%d' % (_col(j), r + 1), v) for j, v in enumerate(row) if v != '' and v is not None)
            rows.append('<row r="%d">%s</row>' % (r + 1, cells))
        z.writestr('xl/worksheets/sheet%d.xml' % (i + 1), '<?xml version="1.0" encoding="UTF-8"?><worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>' + ''.join(rows) + '</sheetData></worksheet>')
    z.close()


def _isnum(s):
    try:
        float(s)
        return s.strip() == s and s != '' and 'n' not in s.lower()
    except ValueError:
        return False


def mess_equations(src, ops, rng, path_base):
    text = open(os.path.join(ROOT, src), encoding='utf-8').read()
    lines = text.split('\n')
    if 'eq_lower' in ops:
        lines = [ln.lower() for ln in lines]
    if 'eq_spaces_in_lags' in ops:
        lines = [ln.replace('(-1)', '( -1 )') for ln in lines]
    if 'eq_unicode' in ops:
        lines = [ln.replace(' - ', ' \u2212 ').replace(' = ', ' \uff1d ', 1) if rng.random() < 0.5 else ln for ln in lines]
    if 'eq_tabs' in ops:
        lines = [ln.replace(' ', '\t', 2) for ln in lines]
    if 'eq_comments' in ops:
        lines = ["' model equations, exported", '# another comment style', '// and another'] + \
                [ln + "   ' trailing comment" if ln.strip() and not ln.startswith("'") and rng.random() < 0.3 else ln
                 for ln in lines]
    if 'eq_blank' in ops:
        lines = sum([[ln, ''] for ln in lines], [])
    if 'eq_unknown_var' in ops:
        lines.append('FAKE_TARGET = NOT_IN_DATA * 2 + 1')
    if 'eq_syntax_error' in ops:
        lines.append('BROKEN = (1 + ')
        lines.append('ALSO BROKEN = = 3')
    if 'eq_dup' in ops:
        good = [ln for ln in lines if '=' in ln and not ln.lstrip().startswith(("'", '#', '//'))]
        if good:
            lines.append(rng.choice(good))
    if 'eq_continuation' in ops:
        out = []
        for ln in lines:
            if len(ln) > 60 and ' + ' in ln and rng.random() < 0.5:
                k = ln.index(' + ', 30) if ' + ' in ln[30:] else ln.index(' + ')
                out += [ln[:k] + ' _', '    ' + ln[k:]]
            else:
                out.append(ln)
        lines = out
    nl = '\r\n' if 'eq_crlf' in ops else '\n'
    text = nl.join(lines)
    p = path_base + '.txt'
    enc = 'latin-1' if 'eq_latin1' in ops else 'utf-8'
    if 'eq_latin1' in ops:
        text = "' \u00e9quations du mod\u00e8le" + nl + text
        text = text.encode('latin-1', errors='replace').decode('latin-1')
    with open(p, 'w', encoding=enc, newline='') as fh:
        if 'eq_bom' in ops and enc == 'utf-8':
            fh.write('\ufeff')
        fh.write(text)
    return p


# ------------------------------------------------------------------ running the pipeline
def run_pipeline(a, b, eq, demo, opts=None):
    """What a user gets from the app for these files. Returns a dict of results."""
    from app.server import Session, build, _summary, _top_rows, _var, _influence, _shocks_for
    from impact.explain import explain, split_tokens
    s = Session()
    try:
        for role, files in (('a', a), ('b', b), ('eq', eq)):
            os.makedirs(os.path.join(s.dir, role), exist_ok=True)
            for f in files:
                shutil.copy(f, os.path.join(s.dir, role, os.path.basename(f)))
        s.funcs = list(demo['funcs'])
        s.opts = dict(opts or {})
        old, sys.stderr = sys.stderr, io.StringIO()
        try:
            M = build(s)
            summ = _summary(s)
            rows, total = _top_rows(M, {}, 10)
            look = _var(M, demo['look']) if (demo['look'] in M.a or demo['look'] in M.b) else None
            drivers = demo['drivers'] or '\n'.join(_shocks_for(M, split_tokens([demo['results']])))
            ex = explain(M, split_tokens([drivers]), split_tokens([demo['results']]), True)
            inf = _influence(M, demo['driver'], '') if demo['driver'] in M.a or demo['driver'] in M.b else None
        finally:
            sys.stderr = old
        st = {r['n']: r['status'] for r in s.check['rows']}
        contrib = {}
        for r in ex.get('results', []):
            for d, c in zip(ex['drivers'], r['c']):
                if c is not None:
                    contrib[(r['name'], d['label'])] = c[-1]
            contrib[(r['name'], 'others')] = r['others'][-1]
        return {'ok': True, 'window': summ['window'], 'differ': summ['differ'], 'status': st,
                'top': [r[0] for r in rows], 'total': total,
                'look_gap': _gap(look),
                'contrib': contrib, 'moved': inf['moved'] if inf else None, 'notes': ex.get('notes', [])}
    finally:
        shutil.rmtree(s.dir, ignore_errors=True)


def _gap(look):
    if not look or not look.get('a') or not look.get('b'):
        return None
    a, b = look['a'][-1], look['b'][-1]
    return None if a is None or b is None else b - a


def close(x, y, rel=1e-7):
    if x is None or y is None:
        return x is y
    if x != x and y != y:
        return True
    return abs(x - y) <= rel * (1 + abs(x) + abs(y))


def compare(clean, got):
    """Differences between a run and the clean run (empty = the same)."""
    out = []
    for k in ('window', 'differ', 'top', 'moved'):
        if clean[k] != got[k]:
            out.append('%s: %s vs %s' % (k, str(got[k])[:80], str(clean[k])[:80]))
    if clean['status'] != got['status']:
        diff = {n for n in set(clean['status']) | set(got['status']) if clean['status'].get(n) != got['status'].get(n)}
        out.append('equation status of %s' % ', '.join(sorted(diff)[:6]))
    if not close(clean['look_gap'], got['look_gap']):
        out.append('gap of the looked-up variable %s vs %s' % (got['look_gap'], clean['look_gap']))
    bad = [k for k in clean['contrib'] if not close(clean['contrib'][k], got['contrib'].get(k), 1e-6)]
    if bad:
        out.append('contributions %s' % ', '.join('%s/%s' % k for k in bad[:4]))
    return out


def main():
    N = int(sys.argv[1]) if len(sys.argv) > 1 else 200
    seed = int(sys.argv[2]) if len(sys.argv) > 2 else 1
    rng = random.Random(seed)
    clean, tables = {}, {}
    for name, d in DEMOS.items():
        clean[name] = run_pipeline([os.path.join(ROOT, d['a'])], [os.path.join(ROOT, d['b'])],
                                   [os.path.join(ROOT, d['eq'])], d)
        tables[name] = (table(d['a']), table(d['b']))
    tmp = tempfile.mkdtemp(prefix='fuzz_')
    report = []
    counts = {'same': 0, 'ran (destructive mess)': 0, 'message': 0, 'DIFFERENT': 0, 'CRASH': 0}
    t0 = time.time()
    for i in range(N):
        name = rng.choice(list(DEMOS))
        d = DEMOS[name]
        ops = choose(rng)
        cosmetic_only = not any(o in DESTRUCTIVE for o in ops) and not any(o in ('eq_unknown_var', 'eq_syntax_error', 'eq_dup') for o in ops)
        run_dir = os.path.join(tmp, 'run%04d' % i)
        os.makedirs(run_dir)
        r2 = random.Random(rng.random())
        try:
            fa = write_table(mess_table(tables[name][0], ops, r2, 'a'), os.path.join(run_dir, 'scen_a'), ops, r2)
            fb = write_table(mess_table(tables[name][1], ops, r2, 'b'), os.path.join(run_dir, 'scen_b'), ops, r2)
            fe = mess_equations(d['eq'], ops, r2, os.path.join(run_dir, 'equations'))
        except Exception:
            print('fuzz writer failed on', ops)
            raise
        try:
            got = run_pipeline([fa], [fb], [fe], d)
            diff = compare(clean[name], got)
            if not diff:
                outcome = 'same'
            elif cosmetic_only:
                outcome = 'DIFFERENT'
            else:
                outcome = 'ran (destructive mess)'
            detail = '; '.join(diff)[:300]
        except SystemExit as e:
            outcome, detail = 'message', str(e)[:300]
        except Exception as e:
            outcome, detail = 'CRASH', '%s: %s | %s' % (type(e).__name__, e, traceback.format_exc().splitlines()[-3][:200])
        counts[outcome] += 1
        report.append([i, name, ' '.join(ops), outcome, detail, run_dir])
        if outcome in ('CRASH', 'DIFFERENT') or (outcome == 'message' and cosmetic_only):
            print('%4d %-6s %-10s %s\n      %s' % (i, name, outcome, ' '.join(ops), detail[:220]))
    with open(os.path.join(ROOT, 'tests', 'fuzz_report.csv'), 'w', newline='') as f:
        w = csv.writer(f)
        w.writerow(['run', 'demo', 'mess', 'outcome', 'detail', 'files'])
        w.writerows(report)
    print('\n%d runs in %.0fs: %s' % (N, time.time() - t0, ', '.join('%s %d' % kv for kv in counts.items())))
    print('files kept in', tmp)
    return 1 if counts['CRASH'] or counts['DIFFERENT'] else 0


if __name__ == '__main__':
    sys.exit(main())
