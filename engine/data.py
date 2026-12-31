"""Scenario data: one scenario (series by period) loaded from one or more files, any layout."""
import os
import re
from array import array
from collections import defaultdict

from engine import files as _files
from engine.files import (
    NAN, _RE_DECCOMMA, _clean, _isnan, _num, decimal_of, parse_period, read_grid, read_xlsx, xlsx_sheets)


# --------------------------------------------------------------------------
# Scenario data


# --------------------------------------------------------------------------


NAME_HDRS = {'mnemonic', 'mnemonics', 'series', 'variable', 'name', 'code', 'ticker',
             'id', 'series id', 'series_id', 'mnem', 'series name', 'var'}


def _is_desc_hdr(h):
    h = h.lower().rstrip(':').strip()
    return ('desc' in h or 'title' in h or h in ('concept', 'label', 'long name', 'longname'))


class Scenario:
    def __init__(self, label):
        self.label = label
        self.blocks = []        # list of lists of period sortkeys
        self.series = {}        # NAME -> (block id, array of floats)
        self.desc = {}
        self.keys = {}          # sortkey -> label
        self.notes = []
        self.dups = 0
        self.dup_names = []
        self.keep_empty = False

    def put(self, name, bid, arr, desc=''):
        name = name.strip().upper()
        if not name:
            return
        if name in self.series:
            self.dups += 1
            old = self.series[name][1]
            same = len(old) == len(arr) and all((x == y) or (x != x and y != y) for x, y in zip(old, arr))
            if len(self.dup_names) < 12:
                self.dup_names.append(name + ('' if same else ' (different values)'))
        self.series[name] = (bid, arr)
        if desc and name not in self.desc:
            self.desc[name] = desc


def _pick_name_col(grid, start, candidates, hdr):
    for j in candidates:
        if j < len(hdr) and hdr[j] in NAME_HDRS:
            return j
    best, bestscore = None, -1
    sample = grid[start:start + 60]
    for j in candidates:
        score = 0
        for r in sample:
            c = _clean(r[j]) if j < len(r) else ''
            if c and _isnan(_num(c)):
                score += 1
        if score > bestscore:
            best, bestscore = j, score
    return best


def _increasing(cands):
    """Keep period cells that form an increasing run (rejects numbers that merely look like dates)."""
    out, last = [], None
    for j, p in cands:
        if not p:
            continue
        if last is None or p[0] > last:
            out.append((j, p))
            last = p[0]
    # a real date axis has (almost) no out-of-order cells
    n = sum(1 for _, p in cands if p)
    return out if n and len(out) >= 0.9 * n else []


def _fix_comma(c):
    t = c.strip()
    if _RE_DECCOMMA.match(t) or re.match(r'^-?\d+,\d+$', t):
        v = _num(t, ',')
        return repr(v) if v == v else c
    return c


def _axis(cands):
    """The period cells of a row or column: an increasing run, or the same periods in any order (one family,
    no repeats beyond a few), returned sorted. Plain years must increase (they could be numbers)."""
    inc = _increasing(cands)
    if inc:
        return inc
    ps = [(j, p) for j, p in cands if p]
    if len(ps) < 3 or len({p[0][1] for _, p in ps}) != 1 or ps[0][1][0][1] == 1:
        return []
    seen, out = set(), []
    for j, p in ps:
        if p[0] not in seen:
            seen.add(p[0])
            out.append((j, p))
    if len(out) < 0.9 * len(ps):
        return []
    return sorted(out, key=lambda x: x[1][0])


def _normalize_periods(sc):
    """Write every file's periods the same way, by their real frequency: quarter-end (or start) dates and
    months like Mar/Jun/Sep/Dec become 2026Q1; one date a month becomes 2026M03; one a year becomes 2026;
    2026:1 becomes 2026Q1 (or 2026M01 when it goes past 4). Files written in different styles then line up."""
    newkeys = {}
    for bid, blk in enumerate(sc.blocks):
        fam = {k[1] for k in blk}
        mp = None
        if len(fam) == 1 and len(blk) >= 2:
            f = fam.pop()
            if f == 5:                                     # dates
                ym = [(k[0], k[2] // 100, k[2] % 100) for k in blk]
                pos = {m % 3 for _, m, _ in ym}
                q = [(y, (m - 1) // 3 + 1) for y, m, _ in ym]
                mo = [(y, m) for y, m, _ in ym]
                yrs = [y for y, _, _ in ym]
                if len(set(q)) == len(blk) and len(pos) == 1 and len(set(mo)) == len(blk) and \
                        len(set(yrs)) < len(blk):
                    mp = {k: ((y, 2, qq), '%dQ%d' % (y, qq)) for k, (y, qq) in zip(blk, q)}
                elif len(set(mo)) == len(blk) and len(set(yrs)) < len(blk):
                    mp = {k: ((y, 3, m), '%dM%02d' % (y, m)) for k, (y, m) in zip(blk, mo)}
                elif len(set(yrs)) == len(blk) and len({(m, d) for _, m, d in ym}) == 1:
                    mp = {k: ((y, 1, 0), str(y)) for k, y in zip(blk, yrs)}
            elif f == 3:                                   # months, e.g. Mar-2026
                ms = [(k[0], k[2]) for k in blk]
                q = [(y, (m - 1) // 3 + 1) for y, m in ms]
                if len({m % 3 for _, m in ms}) == 1 and len(set(q)) == len(blk) and len(blk) >= 3:
                    mp = {k: ((y, 2, qq), '%dQ%d' % (y, qq)) for k, (y, qq) in zip(blk, q)}
            elif f == 4:                                   # 2026:1
                top = max(k[2] for k in blk)
                if top <= 4:
                    mp = {k: ((k[0], 2, k[2]), '%dQ%d' % (k[0], k[2])) for k in blk}
                else:
                    mp = {k: ((k[0], 3, k[2]), '%dM%02d' % (k[0], k[2])) for k in blk}
        if mp:
            labs = sorted(mp.values())
            freq = {2: 'quarter', 3: 'month', 1: 'year'}[labs[0][0][1]]
            sc.notes.append('dates %s .. %s are one a %s: read as %s .. %s'
                            % (sc.keys[blk[0]] if blk[0] in sc.keys else '', sc.keys[blk[-1]] if blk[-1] in sc.keys else '',
                               freq, labs[0][1], labs[-1][1]))
            sc.blocks[bid] = [mp[k][0] for k in blk]
            for k in blk:
                newkeys[mp[k][0]] = mp[k][1]
        else:
            for k in blk:
                newkeys[k] = sc.keys[k]
    sc.keys = newkeys


_RE_SLASH = re.compile(r'^\s*(\d{1,2})/(\d{1,2})/(\d{2,4})(?:\s.*)?$')


def _day_first(grid):
    """Are dates like 01/04/2026 day first (1 April) in this file? Yes if some cell can only be day first
    (31/03/2026), or if reading them month first piles several dates into the same month while day first
    gives one date per month."""
    if _files.DAY_FIRST[0]:
        return True
    cells = []
    for r in grid[:2000]:
        for c in r[:40]:
            m = _RE_SLASH.match(c) if isinstance(c, str) else None
            if m:
                cells.append((int(m.group(1)), int(m.group(2)), int(m.group(3))))
    if len(cells) < 3:
        return False
    if any(a > 12 for a, b, _ in cells) and not any(b > 12 for a, b, _ in cells):
        return True
    if any(b > 12 for a, b, _ in cells):
        return False
    uniq = set(cells)
    mf = len({(y, a) for a, b, y in uniq})
    df = len({(y, b) for a, b, y in uniq})
    return df > mf


def _ingest(sc, grid, serial, path):
    df0 = _files.DAY_FIRST[0]
    _files.DAY_FIRST[0] = _day_first(grid)
    if _files.DAY_FIRST[0] and not df0:
        sc.notes.append('%s: dates read day first (31/03/2026)' % os.path.basename(path))
    try:
        return _ingest1(sc, grid, serial, path)
    finally:
        _files.DAY_FIRST[0] = df0


def _ingest1(sc, grid, serial, path):
    if decimal_of(grid) == ',':                       # 1.234,5 -> 1234.5 before anything reads the numbers
        grid = [[(_fix_comma(c) if isinstance(c, str) else c) for c in r] for r in grid]
        sc.notes.append('%s: numbers use a decimal comma' % os.path.basename(path))
    nonempty = [i for i, r in enumerate(grid) if any(_clean(c) for c in r)]
    if not nonempty:
        raise SystemExit('%s: file is empty' % path)
    # long format (series, date, value): its header may sit under a few title rows
    for h in nonempty[:12]:
        hdr = [_clean(c).lower() for c in grid[h]]

        def find(cands):
            for j, c in enumerate(hdr):
                if c in cands:
                    return j
            return -1
        vcol = find({'value', 'val', 'data', 'obs_value', 'amount'})
        dcol = find({'date', 'period', 'time', 'obs', 'datetime', 'quarter', 'month', 'year'})
        scol = find(NAME_HDRS)
        if vcol >= 0 and dcol >= 0 and scol >= 0 and len([c for c in hdr if c]) <= 10:
            return _ingest_long(sc, grid, h, scol, dcol, vcol, serial, path)

    rows_hdr = None
    for i in nonempty[:25]:
        cols = _axis([(j, parse_period(c, serial)) for j, c in enumerate(grid[i])])
        if len(cols) >= 3:
            rows_hdr = (i, cols)
            break
    cols_best = None
    for c in range(4):
        idx = _axis([(i, parse_period(r[c], serial) if c < len(r) else None)
                     for i, r in enumerate(grid)])
        if len(idx) >= 3 and (cols_best is None or len(idx) > len(cols_best[1])):
            cols_best = (c, idx)
    nr = len(rows_hdr[1]) if rows_hdr else 0
    nc = len(cols_best[1]) if cols_best else 0
    if nr == 0 and nc == 0:
        raise SystemExit('%s: could not find a row or column of dates/periods '
                         '(e.g. 2026Q1, 2026-03-31, 2026:1).' % path)
    if nr >= nc:
        _ingest_rows(sc, grid, rows_hdr[0], rows_hdr[1], path)
    else:
        _ingest_cols(sc, grid, cols_best[0], cols_best[1], path)


def _ingest_rows(sc, grid, i, cols, path):
    for _, p in cols:
        sc.keys[p[0]] = p[1]
    datecols = set(j for j, _ in cols)
    hdr = [_clean(c).lower() for c in grid[i]]
    width = max(len(r) for r in grid[i:i + 50])
    nondate = [j for j in range(width) if j not in datecols]
    if not nondate:
        raise SystemExit('%s: no column with series names found' % path)
    namecol = _pick_name_col(grid, i + 1, nondate, hdr)
    desccol = next((j for j in nondate if j < len(hdr) and _is_desc_hdr(hdr[j])), None)
    bid = len(sc.blocks)
    sc.blocks.append([p[0] for _, p in cols])
    n = 0
    jlist = [j for j, _ in cols]
    for r in grid[i + 1:]:
        name = _clean(r[namecol]) if namecol < len(r) else ''
        if not name:
            continue
        L = len(r)
        arr = array('d', (_num(r[j]) if j < L else NAN for j in jlist))
        if all(_isnan(v) for v in arr) and not sc.keep_empty:
            continue
        desc = _clean(r[desccol]) if desccol is not None and desccol < L else ''
        sc.put(name, bid, arr, desc)
        n += 1
    sc.notes.append('%s: series in rows, %d series x %d periods (%s .. %s), names from column %d'
                    % (os.path.basename(path), n, len(cols), cols[0][1][1], cols[-1][1][1], namecol + 1))


def _ingest_cols(sc, grid, c, idx, path):
    for _, p in idx:
        sc.keys[p[0]] = p[1]
    first = idx[0][0]
    pre = [i for i in range(first) if any(_clean(x) for x in grid[i])]
    if not pre:
        raise SystemExit('%s: dates are in column %d but there is no header row with series names'
                         % (path, c + 1))
    namerow, descrow = None, None
    for i in pre:
        lab = _clean(grid[i][c] if c < len(grid[i]) else '').lower().rstrip(':').strip()
        if not lab and c > 0:
            lab = _clean(grid[i][0]).lower().rstrip(':').strip()
        if lab in NAME_HDRS and namerow is None:
            namerow = i
        elif _is_desc_hdr(lab) and descrow is None:
            descrow = i
    if namerow is None:
        best = -1
        for i in pre:
            sc_ = sum(1 for j, x in enumerate(grid[i]) if j > c and _clean(x) and _isnan(_num(x)))
            if sc_ > best:
                best, namerow = sc_, i
    names = grid[namerow]
    descs = grid[descrow] if descrow is not None else []
    bid = len(sc.blocks)
    sc.blocks.append([p[0] for _, p in idx])
    rows = [grid[i] for i, _ in idx]
    n = 0
    for j in range(c + 1, len(names)):
        name = _clean(names[j])
        if not name:
            continue
        arr = array('d', (_num(r[j]) if j < len(r) else NAN for r in rows))
        if all(_isnan(v) for v in arr) and not sc.keep_empty:
            continue
        sc.put(name, bid, arr, _clean(descs[j]) if j < len(descs) else '')
        n += 1
    sc.notes.append('%s: series in columns, %d series x %d periods (%s .. %s), names from row %d'
                    % (os.path.basename(path), n, len(idx), idx[0][1][1], idx[-1][1][1], namerow + 1))


def _ingest_long(sc, grid, h, scol, dcol, vcol, serial, path):
    data = defaultdict(dict)
    for r in grid[h + 1:]:
        if max(scol, dcol, vcol) >= len(r):
            continue
        p = parse_period(r[dcol], serial)
        name = _clean(r[scol])
        if not p or not name:
            continue
        sc.keys[p[0]] = p[1]
        data[name][p[0]] = _num(r[vcol])
    keys = sorted(set(k for d in data.values() for k in d))
    bid = len(sc.blocks)
    sc.blocks.append(keys)
    for name, d in data.items():
        sc.put(name, bid, array('d', (d.get(k, NAN) for k in keys)))
    sc.notes.append('%s: long format (series, date, value), %d series' % (os.path.basename(path), len(data)))


def load_scenario(paths, label, sheet=None, keep_empty=False):
    """Read scenario data. For an .xlsx with no sheet named, every sheet with a row or column of dates is
    read; sheets without dates (notes, metadata) are skipped and listed in sc.notes."""
    sc = Scenario(label)
    sc.keep_empty = keep_empty
    for p in paths:
        if sheet is None and os.path.splitext(p)[1].lower() in ('.xlsx', '.xlsm'):
            names = xlsx_sheets(p)
            read = 0
            for k, nm in enumerate(names):
                grid, serial = read_xlsx(p, k + 1), True
                if not any(any(_clean(c) for c in r) for r in grid):
                    continue
                try:
                    _ingest(sc, grid, serial, '%s [%s]' % (p, nm))
                    read += 1
                except (SystemExit, ValueError) as e:
                    sc.notes.append('%s: sheet %r skipped (%s)' % (os.path.basename(p), nm, str(e).split(': ', 1)[-1][:80]))
            if not read:
                raise SystemExit('%s: no sheet with a row or column of dates' % p)
        else:
            grid, serial = read_grid(p, sheet)
            _ingest(sc, grid, serial, p)
    _normalize_periods(sc)
    if sc.dups:
        sc.notes.append('%d series name%s twice; the last one is used: %s%s' % (
            sc.dups, ' appears' if sc.dups == 1 else 's appear', ', '.join(sc.dup_names),
            ' ...' if sc.dups > len(sc.dup_names) else ''))
    return sc


def load_meta(path):
    grid, _ = read_grid(path)
    hdr = [_clean(c).lower() for c in grid[0]]
    nc = next((j for j, h in enumerate(hdr) if h in NAME_HDRS), 0)
    dc = next((j for j, h in enumerate(hdr) if _is_desc_hdr(h)), 1)
    out = {}
    for r in grid[1:]:
        if nc < len(r) and dc < len(r) and _clean(r[nc]):
            out[_clean(r[nc]).upper()] = _clean(r[dc])
    return out
