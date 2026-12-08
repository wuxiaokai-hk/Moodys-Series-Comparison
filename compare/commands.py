"""Terminal commands: info, top, explain, path, impact, attribute, influence, importance, layers, ..."""
import csv
import math
import os
import re
import sys
import time
from collections import Counter, defaultdict

from engine.files import NAN, parse_period
from engine.formulas import EvalError
from engine.equations import EQ_EXT, _logical_lines, parse_equation_line
from engine.graph import compute_groups, layer_chain
from engine.model import parse_shock
from engine.fmt import KIND_TEXT, _r, fmt, fpct, fsh
from engine.build import _norm
from compare.importance import aggregate_importance, compute_importance, compute_importance_fast
from compare.summary import pick_key_vars
from compare.report_data import write_check
from compare.report import build_report


# --------------------------------------------------------------------------
# Terminal commands


# --------------------------------------------------------------------------


def cmd_info(M, args, eqstats=None, fails=None):
    print('Scenario A: %s' % M.A.label)
    for n in M.A.notes:
        print('   ', n)
    print('Scenario B: %s' % M.B.label)
    for n in M.B.notes:
        print('   ', n)
    print('Periods: %s .. %s (%d), %d per year' % (M.labels[0], M.labels[-1], M.T, M.ppy))
    print('Series: %d in both, %d only in A, %d only in B' % (len(M.common), len(M.only_a), len(M.only_b)))
    print('Comparison window: %s .. %s' % (M.labels[M.ws], M.labels[M.we]))
    if M.eqs_b_all is not None:
        c = Counter(M.eq_status.values())
        print('Equations A vs B: %d changed, %d only in A (set directly in B), %d only in B (set directly in A); '
              'the rest identical' % (c.get('changed', 0), c.get('only_a', 0), c.get('only_b', 0)))
    if M.geo_codes:
        cnt = Counter(M.geo(n) for n in M.common if M.geo(n))
        print('Geography: separator "%s", %d codes (%s%s); %d series have no geography'
              % (M.geo_sep, len(M.geo_codes), ', '.join(g for g, _ in cnt.most_common(8)),
                 ', ...' if len(M.geo_codes) > 8 else '', sum(1 for n in M.common if not M.geo(n))))
    else:
        print('Geography: no geography codes found (no name ending that is shared by 3+ concepts)')
    print('Series that differ: %d' % len(M.differs))
    if eqstats:
        print('Equations: %s' % ', '.join('%s=%d' % kv for kv in sorted(eqstats.items())))
        if M.exog or M.exog_missing:
            print('Set exogenously by the modeller (--exog): %d with an equation, treated as assumptions%s' % (
                len(M.exog), ('; %d listed names have no equation: %s' % (len(M.exog_missing), ', '.join(M.exog_missing[:8])))
                if M.exog_missing else ''))
        print('Add-factor series found: %d (suffix %s), e.g. %s' % (
            len(M.af_series), ','.join(M.af_suffixes), ', '.join(sorted(M.af_series)[:5])))
        bad = Counter(e.why for e in M.eqs.values() if not e.evaluable)
        for why, c in bad.most_common():
            print('    not evaluable: %d (%s)' % (c, why))
        errs, fits = Counter(), []
        for n in list(M.differs)[:3000]:
            d = M.dyn(n)
            if d and 'error' in d:
                errs[re.sub(r'series \S+', 'series X', d['error'])] += 1
        for why, c in errs.most_common(8):
            print('    evaluation error: %d (%s)' % (c, why))
        missing = Counter()
        for e in M.eqs.values():
            for d in e.drivers:
                if d not in M.a and d not in M.b and d not in M.eqs:
                    missing[d] += 1
        if missing:
            print('    drivers not found in data: %d, e.g. %s'
                  % (len(missing), ', '.join(n for n, _ in missing.most_common(8))))
    if fails:
        print('Lines with "=" that could not be read (first %d):' % len(fails))
        for f in fails[:10]:
            print('   ', f)
    print('Loaded in %.1fs' % M.load_secs)


def _filter(M, names, args):
    out = names
    if getattr(args, 'geo', None):
        g = args.geo.upper()
        out = [n for n in out if M.geo(n) == g]
    if getattr(args, 'match', None):
        rx = re.compile(args.match, re.I)
        out = [n for n in out if rx.search(n) or rx.search(M.desc.get(n, ''))]
    if getattr(args, 'type', None):
        out = [n for n in out if M.kind(n) == args.type.upper()]
    return out


def _formula_af(M, n):
    d = M.dyn(n)
    if not d or 'error' in d:
        return None, None
    return d['formula_share_end'], d['af_share_end'] if d['af_changed'] else 0.0


def cmd_top(M, args):
    names = _filter(M, M.ranked(), args)
    print('A = %s   B = %s   window %s..%s   %d series differ'
          % (M.A.label, M.B.label, M.labels[M.ws], M.labels[M.we], len(M.differs)))
    print('score = largest gap / typical period-to-period move of the series in A')
    print('formula / add-f. = share of the gap at the window end explained by the drivers / by the add-factor\n')
    w = max([len(n) for n in names[:args.n]] + [6])
    print('%-*s %7s %11s %9s %9s %8s %7s %7s  %s' % (w, 'series', 'score', 'max gap', 'max %', 'end %',
                                                     'starts', 'formula', 'add-f.', 'type'))
    for n in names[:args.n]:
        s = M.stats[n]
        fs, af = _formula_af(M, n)
        print('%-*s %7.1f %11s %9s %9s %8s %7s %7s  %s  %s' % (
            w, n, s['score'], fmt(s['dmax']), fpct(s['pmax']), fpct(s['pend']),
            M.labels[s['first']] if s['first'] is not None else '', fsh(fs) if fs is not None else '',
            fsh(af) if af is not None else '', M.kind(n), M.desc.get(n, '')[:40]))
    if args.csv:
        with open(args.csv, 'w', newline='', encoding='utf-8') as f:
            wr = csv.writer(f)
            wr.writerow(['series', 'description', 'geo', 'type', 'score', 'max_gap', 'max_gap_period',
                         'max_gap_pct', 'end_gap', 'end_gap_pct', 'first_divergence',
                         'share_from_formula_end', 'share_from_addfactor_end', 'addfactor_series'])
            for n in M.ranked():
                s = M.stats[n]
                fs, af = _formula_af(M, n)
                wr.writerow([n, M.desc.get(n, ''), M.geo(n), M.kind(n), _r(s['score']), _r(s['dmax']),
                             M.labels[s['tmax']], _r(s['pmax']), _r(s['dend']), _r(s['pend']),
                             M.labels[s['first']] if s['first'] is not None else '',
                             _r(fs, 4), _r(af, 4), M.af.get(n, '')])
        print('\nAll %d differing series written to %s' % (len(M.differs), args.csv))


def cmd_addfactors(M, args):
    """Formula vs add-factor for every equation whose variable differs."""
    rows = []
    for n in M.ranked():
        if n not in M.eqs or not M.eqs[n].evaluable:
            continue
        d = M.dyn(n)
        if not d or 'error' in d:
            continue
        rows.append((n, d))
    rows.sort(key=lambda r: -abs(r[1]['af_end']) / (abs(r[1]['gap_end']) + 1e-30) if r[1]['af_changed'] else 0)
    changed = [r for r in rows if r[1]['af_changed']]
    print('%d of %d differing equations have a changed add-factor/residual.\n' % (len(changed), len(rows)))
    w = max([len(n) for n, _ in rows[:args.n]] + [6])
    print('%-*s %11s %9s %8s %8s %8s  %s' % (w, 'series', 'gap end', 'gap %', 'formula', 'add-f.', 'other', 'add-factor series'))
    for n, d in (changed if not args.all else rows)[:args.n]:
        s = M.stats[n]
        afn = d['af_name'] or ''
        afc = ''
        st = M.stats.get(afn) if afn else None
        if st and st['differs']:
            afc = ' (changed: largest %s in %s)' % (fmt(st['dmax']), M.labels[st['tmax']])
        elif afn:
            afc = ' (series unchanged; residual moved)'
        ge = d['gap_end']
        oth = d['inter_end'] / ge if abs(ge) > 1e-12 else None
        print('%-*s %11s %9s %8s %8s %8s  %s%s' % (w, n, fmt(ge), fpct(s['pend']), fsh(d['formula_share_end']),
                                                fsh(d['af_share_end']) if d['af_changed'] else '     0%', fsh(oth), afn, afc))


def _period_index(M, label):
    if label is None:
        return None
    labs = M.labels[M.ws:M.we + 1]
    if label in labs:
        return labs.index(label)
    p = parse_period(label)
    if p:
        for i, k in enumerate(M.keys[M.ws:M.we + 1]):
            if k == p[0]:
                return i
    raise SystemExit('period %s is not in the window %s..%s' % (label, labs[0], labs[-1]))


def print_contrib(M, n, prefix='', at=None):
    """Print each driver's contribution to the gap of n at one period. Returns contributions."""
    d = M.dyn(n, periods=True)
    eq = M.eqs.get(n)
    if eq is None:
        if n in M.exog:
            print(prefix + '(set exogenously by the modeller: its equation is switched off, so its whole gap is a '
                           'scenario choice. Equation: %s)' % M.exog[n].text[:200])
        else:
            print(prefix + '(no equation: an assumption set by the scenario)')
        return None
    if not d or 'error' in d:
        print(prefix + '(cannot evaluate: %s)' % (d['error'] if d else eq.why))
        ch = [p for p in M.parents.get(n, []) if p in M.differs]
        if ch:
            print(prefix + 'drivers that differ: ' + ', '.join(ch[:15]))
        return None
    i = d['iend'] if at is None else at
    g = d['gap'][i]
    lab = M.labels[M.ws + i]
    print('%sgap B-A in %s = %s' % (prefix, lab, fmt(g)))
    items = sorted(((k, v[i]) for k, v in d['contrib'].items()), key=lambda kv: -abs(kv[1]))
    rows = [(k, v) for k, v in items]
    if d['af']:
        nm = d['af_name'] or 'residual'
        rows.append((M.af_label(n) + ' (formula + add-factor)' if n in M.eq_status else
                     ('add-factor %s' % nm if d['af_name'] else 'add-factor / residual change'), d['af'][i]))
    rows.append(('(interaction, non-linear)', d['inter'][i]))
    big = max([abs(v) for _, v in rows if v == v] + [abs(g) if g == g else 0, 1e-300])
    for k, v in rows:
        if k.startswith('(') and abs(v) < 1e-3 * big:
            continue
        sh = v / g if abs(g) > 1e-12 * big else None
        print('%s  %s %-12s %s' % (prefix, fsh(sh), fmt(v), k))
    if not d['contrib'] and not d['af']:
        print(prefix + '  none of its drivers differ and its add-factor did not change')
    return d


def cmd_explain(M, args):
    root = _norm(M, args.var)
    at = _period_index(M, args.at)
    seen = {root}

    def head(n, prefix):
        s = M.stats.get(n)
        info = ('gap at end %s (%s)' % (fmt(s['dend']), fpct(s['pend']))) if s and s['differs'] else 'no difference'
        print('%s%s  %s  [%s]' % (prefix, n, info, 'set exogenously by the modeller' if n in M.exog else KIND_TEXT.get(M.kind(n), '')))

    def rec(n, depth, prefix):
        d = print_contrib(M, n, prefix + '    ', at)
        if depth <= 1 or not d:
            return
        i = d['iend'] if at is None else at
        g = d['gap'][i]
        for k, c in sorted(d['contrib'].items(), key=lambda kv: -abs(kv[1][i])):
            if k in seen or (abs(g) > 1e-12 and abs(c[i] / g) < args.min_share):
                continue
            seen.add(k)
            print()
            head(k, prefix + '  > ')
            rec(k, depth - 1, prefix + '    ')

    head(root, '')
    if M.desc.get(root):
        print('   ', M.desc[root])
    if root in M.eqs:
        print('    equation: %s' % M.eqs[root].text[:300])
    rec(root, args.depth, '')
    if args.by_period:
        d = M.dyn(root, periods=True)
        if d and 'error' not in d:
            labs = M.labels[M.ws:M.we + 1]
            cols = sorted(d['contrib'], key=lambda k: -abs(d['end'][k]))[:7]
            hdr = cols + (['add-factor'] if d['af'] else [])
            print('\nBy period, contribution to the gap of %s:' % root)
            print('%-9s %11s ' % ('period', 'gap') + ' '.join('%11s' % h[:11] for h in hdr))
            for i, lab in enumerate(labs):
                vals = [d['contrib'][k][i] for k in cols] + ([d['af'][i]] if d['af'] else [])
                print('%-9s %11s ' % (lab, fmt(d['gap'][i])) + ' '.join('%11s' % fmt(v) for v in vals))
    print('\nHow to read: each line is how much the gap (B-A) of the variable would be if ONLY that input '
          'moved from A to B, with the equation re-solved through time (so effects via its own lags are '
          'credited to the input that caused them).')


def cmd_path(M, args):
    x, y = _norm(M, args.x), _norm(M, args.y)
    ps = M.ranked_paths(x, y, k=args.k)
    if not ps:
        back = M.paths(y, x, k=1)
        print('%s does not affect %s through the loaded equations.' % (x, y))
        if back:
            print('(The reverse is true: %s -> %s)' % (y, ' -> '.join(back[0][1:])))
        if not M.children.get(x):
            print('%s is an end point: no other equation uses it.' % x)
        return
    _print_impact(M, x, y, None)
    print('\nChannels (ordered by how much of the change they carry):')
    for i, p in enumerate(ps, 1):
        print('Path %d:' % i)
        prod = 1.0
        ok = True
        for j, n in enumerate(p):
            s = M.stats.get(n)
            gap = ('%s (%s)' % (fmt(s['dend']), fpct(s['pend']))) if s and s['differs'] else 'no difference'
            if j == 0:
                print('   %s   gap at end %s' % (n, gap))
                continue
            sh = M.share(n, p[j - 1])
            if sh is None:
                ok = False
                shtxt = 'share n/a'
            else:
                prod *= sh
                shtxt = '%.0f%% of its gap comes from %s' % (100 * sh, p[j - 1])
            print('-> %s   gap at end %s   [%s]' % (n, gap, shtxt))
        if ok:
            print('   approx. share of %s\'s gap along this path: %.0f%%' % (y, 100 * prod))
        print()


def _print_impact(M, x, y, shock):
    eff, info = M.impact(x, y, shock)
    rng = range(M.ws, M.we + 1)
    labs = [M.labels[t] for t in rng]
    ey = eff.get(y)
    what = 'its change from A to B' if shock is None else ('a %s%s shock over the window' % (
        ('+' if shock[1] >= 0 else '') + ('%g' % shock[1]), '%' if shock[0] == 'pct' else ' unit'))
    if ey is None:
        print('%s cannot be re-solved (no evaluable equation), so the impact cannot be simulated.' % y)
        return
    A, Bv = M.series(y, 'a'), M.series(y, 'b')
    gap = [Bv[t] - A[t] for t in rng]
    iend = max(i for i, g in enumerate(ey) if g == g) if any(g == g for g in ey) else len(ey) - 1
    print('Impact of %s (%s) on %s, re-solving %d equations in between:' % (x, what, y, info['nodes']))
    pe = ey[iend] / abs(A[M.ws + iend]) * 100 if A[M.ws + iend] else NAN
    line = '  at %s: %s changes by %s (%s)' % (labs[iend], y, fmt(ey[iend]), fpct(pe))
    if shock is None and abs(gap[iend]) > 1e-12:
        line += ' = %.0f%% of its total gap %s' % (100 * ey[iend] / gap[iend], fmt(gap[iend]))
    print(line)
    if info['blocked']:
        print('  note: %d variables in between have no evaluable equation and were held fixed (e.g. %s)'
              % (len(info['blocked']), ', '.join(info['blocked'][:5])))
    return eff, gap, labs


def cmd_impact(M, args):
    x = _norm(M, args.x)
    shock = parse_shock(args.shock)
    if args.y:
        y = _norm(M, args.y)
        if y != x and y not in M.descendants(x):
            print('%s does not affect %s through the loaded equations (no chain of equations links them).' % (x, y))
            return
        r = _print_impact(M, x, y, shock)
        if r and args.by_period:
            eff, gap, labs = r
            print('\n%-9s %12s %12s %8s' % ('period', 'impact', 'total gap', 'share'))
            for i, lab in enumerate(labs):
                sh = eff[y][i] / gap[i] if shock is None and abs(gap[i]) > 1e-12 else None
                print('%-9s %12s %12s %8s' % (lab, fmt(eff[y][i]), fmt(gap[i]), fsh(sh)))
        return
    eff, info = M.impact(x, None, shock)
    rows = []
    for n, e in eff.items():
        if n == x:
            continue
        v = e[-1] if e[-1] == e[-1] else NAN
        a = M.series(n, 'a')[M.we]
        p = v / abs(a) * 100 if a else NAN
        g = M.stats.get(n, {}).get('dend')
        rows.append((n, v, p, (v / g) if (shock is None and g) else None))
    rows.sort(key=lambda r: -abs(r[2]) if r[2] == r[2] else 0)
    print('Variables affected by %s (%d re-solved). Effect at %s:' % (x, info['nodes'], M.labels[M.we]))
    print('%-24s %12s %9s %8s' % ('variable', 'effect', '%', 'of gap'))
    for n, v, p, s in rows[:args.n]:
        print('%-24s %12s %9s %8s' % (n, fmt(v), fpct(p), fsh(s) if s is not None else ''))


def cmd_importance(M, args):
    keys = pick_key_vars(M, getattr(args, 'key_list', None), 8)
    lg = lambda m: print(m, file=sys.stderr)
    if args.method == 'exact':
        res, share, targets = compute_importance(M, args.max_shocks, keys, log=lg)
    else:
        res, share, targets = compute_importance_fast(M, keys, log=lg)
    full = (res, share, targets)
    if args.geo or args.match:
        sel = targets
        if args.geo:
            gs = {g.strip().upper() for g in args.geo.split(',')}
            sel = [y for y in sel if (M.geo(y) or '(NONE)') in gs]
        if args.match:
            rx = re.compile(args.match, re.I)
            sel = [y for y in sel if rx.search(y) or rx.search(M.desc.get(y, ''))]
        if not sel:
            raise SystemExit('no variable that moved matches --geo/--match (geographies: %s)'
                             % ', '.join(sorted(M.geo_codes)[:20]))
        targets = sel
        res = aggregate_importance(M, share, targets, keys)
        share = {y: share[y] for y in targets if y in share}
    col = {'all': 'w_all', 'concept': 'w_concept', 'key': 'w_key'}[args.weight]
    rows = sorted(res.values(), key=lambda r: -abs(r[col] or 0))
    print('Importance of each scenario shock = average share of the gaps it explains (whole window, %s weights).'
          % args.weight)
    print('%d variables with an equation moved%s; %d shocks.\n' % (
        len(targets), (' in ' + ', '.join(x for x in (args.geo, args.match) if x)) if (args.geo or args.match) else '', len(rows)))
    print('%-28s %-12s %8s %8s %8s %7s %7s  %s' % ('shock', 'type', 'all vars', 'concept', 'key vars', '>=10%', '>=50%', 'explains most of'))
    for r in rows[:args.n]:
        lab = M.af_label(r['series']) if r['kind'] == 'addfactor' else r['series']
        top = ', '.join('%s %.0f%%' % (y, 100 * v) for y, v in r['top'][:3])
        print('%-28s %-12s %7.1f%% %7.1f%% %8s %7d %7d  %s' % (lab[:28], r['type'], 100 * r['w_all'], 100 * r['w_concept'],
              ('%7.1f%%' % (100 * r['w_key'])) if r['w_key'] is not None else '-', r['n10'], r['n50'], top))
    if args.csv:
        with open(args.csv, 'w', newline='', encoding='utf-8') as f:
            w = csv.writer(f)
            w.writerow(['shock', 'type', 'description', 'importance_all_vars', 'importance_by_concept',
                        'importance_key_vars', 'vars_explained_10pct', 'vars_explained_50pct', 'variables_it_feeds'])
            for r in rows:
                w.writerow([r['id'], r['type'], r['desc'], _r(r['w_all'], 4), _r(r['w_concept'], 4), _r(r['w_key'], 4),
                            r['n10'], r['n50'], r['reach']])
        base = os.path.splitext(args.csv)[0] + '_matrix.csv'
        with open(base, 'w', newline='', encoding='utf-8') as f:
            w = csv.writer(f)
            w.writerow(['variable', 'description', 'shock', 'share_of_gap'])
            for y in sorted(share):
                for sid, v in sorted(share[y].items(), key=lambda kv: -abs(kv[1])):
                    if abs(v) >= 0.01:
                        w.writerow([y, M.desc.get(y, ''), sid, _r(v, 4)])
        print('\nRanking written to %s; every variable x shock share (>=1%%) to %s' % (args.csv, base))
    if args.out:
        if not args.out.lower().endswith(('.html', '.htm')):
            args.out += '.html'
        for k, v in (('embed', 'auto'), ('max_decomp', 50000), ('context', 8), ('focus', None), ('summary_n', 8),
                     ('importance', True), ('influence_n', 20)):
            if not hasattr(args, k):
                setattr(args, k, v)
        args.importance_method = args.method
        args.imp_pre = full
        args.open_view = {'tab': 'imp', 'geo': (args.geo or '').split(',')[0].strip().upper() or None,
                          'weight': args.weight, 'match': args.match}
        print('', file=sys.stderr)
        build_report(M, args, getattr(args, 'eqstats', None))


_MASK_KEEP = {'AR', 'MA', 'SAR', 'SMA', 'UNCOND', 'INCOND', 'ESTSMPL', 'ESTSAMPLE', 'LOG', 'DLOG', 'D', 'EXP',
              'ABS', 'SQR', 'SQRT', 'AND', 'OR', 'NOT', 'NA'}


def _mask(t):
    """Equation text with every name and number hidden, so it can be shared: names -> x, numbers -> 9.
    EViews functions (@MOVAV ...) and keywords (AR, UNCOND, DLOG ...) stay visible, as do operators,
    brackets and spaces; any unusual character is shown as <U+XXXX name>."""
    import unicodedata

    def word(m):
        w = m.group(0)
        if w.startswith('@') or w.upper() in _MASK_KEEP:
            return w
        return '9' if w[0].isdigit() else 'x'
    t = re.sub(r'@?[A-Za-z0-9_]+(?:\.[0-9]+)?', word, t)
    return ''.join(c if (c.isascii() and (c.isprintable() or c == ' ')) else
                   '<U+%04X %s>' % (ord(c), unicodedata.name(c, 'unnamed').lower()) for c in t)


def _mask_why(w):
    """Mask only the quoted equation snippets in an error message."""
    return re.sub(r'(["\'])(.*?)\1', lambda m: m.group(1) + _mask(m.group(2)) + m.group(1), w)


def cmd_mask(args):
    """Print equations containing [ or AR/MA terms in a masked form that is safe to share."""
    files = []
    for q in args.eq:
        if os.path.isdir(q):
            for root, _, fs in os.walk(q):
                files += [os.path.join(root, f) for f in sorted(fs) if os.path.splitext(f)[1].lower() in EQ_EXT]
        else:
            files.append(q)
    keep = re.compile(args.match, re.I) if args.match else None
    shown = 0
    for f in files:
        with open(f, 'r', encoding='utf-8-sig', errors='replace') as fh:
            raw = fh.read()
        for ln in _logical_lines(raw):
            if keep and not keep.search(ln):
                continue
            if not keep and not re.search(r'[\[\uff3b]|\b(ar|ma)\s*\(', ln, re.I):
                continue
            r = parse_equation_line(ln, os.path.basename(f))
            ok = r is not None and not isinstance(r, tuple) and r.evaluable
            if args.failed and ok:
                continue
            why = '' if r is None or isinstance(r, tuple) else r.why
            print('%-4s %s' % ('ok' if ok else 'FAIL', _mask(ln)))
            if why:
                print('     reason: %s' % _mask_why(why))
            shown += 1
            if shown >= args.n:
                print('... (first %d shown; -n to change)' % args.n)
                return
    if not shown:
        print('No matching equation lines found.')


def cmd_layers(M, args):
    """Print how many layers of variables each variable affects (longest chain of equations)."""
    L = args.layers
    names, alab = args.layers_area
    keep = [n for n in L if n in M.parents or n in M.children]
    if args.match:
        rx = re.compile(args.match, re.I)
        keep = [n for n in keep if rx.search(n)]
    k = 1 if (args.by_area and names) else 0
    hist = Counter(L[n][k] for n in keep if L[n][k] is not None)
    print('Layers%s: longest chain of equations from each variable downstream; a loop counts as one layer.'
          % ((' into %s' % alab) if k else ' (overall)'))
    print('  layers  variables')
    for d in sorted(hist):
        print('  %6d  %d' % (d, hist[d]))
    if k:
        print('  (cannot reach %s: %d)' % (alab, sum(1 for n in keep if L[n][1] is None)))
    top = sorted((n for n in keep if L[n][k] is not None), key=lambda n: (-L[n][k], n))[:args.n]
    print()
    for n in top:
        ch = layer_chain(L, n, area=bool(k))
        print('%-28s %3d  %s%s' % (n, L[n][k], ' -> '.join(ch[1:8]), ' -> ...' if len(ch) > 8 else ''))
    if names:
        aset = set(names)
        feeds = defaultdict(list)
        for t in names:
            for p in M.parents.get(t, ()):
                if p not in aset:
                    feeds[p].append(t)
        print('\n%d variables outside %s feed it directly (%d of its variables use at least one):'
              % (len(feeds), alab, len({t for ts in feeds.values() for t in ts})))
        for p in sorted(feeds, key=lambda p: (-len(feeds[p]), p))[:args.n]:
            ts = sorted(feeds[p])
            print('  %-26s -> %3d  %s%s' % (p, len(ts), ', '.join(ts[:6]), ', ...' if len(ts) > 6 else ''))
        outs = getattr(args, 'area_out', None) or []
        print('\n%d variables outside %s use it directly (one step, not traced further):' % (len(outs), alab))
        for o, ts, g in outs[:args.n]:
            print('  %-26s <- %3d  gap at end %s  uses %s%s' % (o, len(ts), '   n/a' if g is None else '%+6.2f%%' % g,
                                                           ', '.join(ts[:6]), ', ...' if len(ts) > 6 else ''))


def cmd_groups(M, args):
    """Print the tree of groups: each group, its size and the key variables joining it to the rest."""
    names = set(M.parents)
    for ps in M.parents.values():
        names.update(ps)
    nodes = sorted(names)
    idx = {n: i for i, n in enumerate(nodes)}
    par = [[idx[p] for p in M.parents.get(n, ()) if p in idx] for n in nodes]
    t = time.time()
    G = compute_groups(nodes, par, geo=(M.geo if getattr(M, 'geo_codes', None) else None), boxes=args.map_boxes,
                       by_geo=getattr(args, 'map_geo', False), desc=(getattr(M, 'desc', None) or {}).get)
    print('Groups in %.1fs, at most %d boxes per view. Key variables = the fewest variables that every link '
          'between the group and the rest of the model passes through.' % (time.time() - t, G['boxes']))
    shown = [0]

    def walk(ts, ind, d):
        for g in ts:
            if shown[0] >= args.n:
                return
            shown[0] += 1
            ks = [nodes[i] for i in g['k']]
            print('%s%-28s %6d variables  %s %d key%s: %s%s' % (
                '  ' * ind, g['lab'][:28], len(g['m']), '*' if 0 < len(ks) <= args.max_keys else ' ',
                len(ks), '' if len(ks) == 1 else 's', ', '.join(ks[:6]), ', ...' if len(ks) > 6 else ''))
            if g.get('ch') and d < args.depth:
                walk(g['ch'], ind + 1, d + 1)
    walk(G['tree'], 0, 1)

    def allg(ts):
        for g in ts:
            yield g
            yield from allg(g.get('ch') or [])
    iso = [g for g in allg(G['tree']) if 0 < len(g['k']) <= args.max_keys]
    print('\n* = joined to the rest through %d key variable%s or fewer (%d groups at any level).'
          % (args.max_keys, '' if args.max_keys == 1 else 's', len(iso)))


def cmd_check(M, args):
    write_check(M, args.out)


def cmd_influence(M, args):
    shock = parse_shock(args.shock)
    reach = M.reach_counts()
    if args.x:
        x = _norm(M, args.x)
        r = M.influence(x, shock, args.thr)
        what = 'its change from A to B' if shock is None else ('%s%s' % (args.shock, '' if args.shock.endswith('%') else ' unit(s)'))
        if r['mode'] == 'addfactor':
            what = 'its add-factor change from A to B (equation of %s re-solved)' % r['target']
        if r['mode'] == 'addfactor':
            print('%s: add-factor of %s; linked to %d variables in total (including %s).' % (
                x, r['target'], r['reach'], r['target']))
        else:
            print('%s: used directly by %d equations; linked to %d variables in total.' % (
                x, len(M.children.get(x, [])), reach.get(x, 0)))
        print('Changing %s by %s, re-solving %d equations:' % (x, what, r['resolved']))
        print('  %d variables move by >= %g%% of their level at some point: %d by >= 1%%, %d by 0.1-1%%, %d by %g-0.1%%'
              % (r['moved'], args.thr, r['ge1'], r['b01'], r['b001'], args.thr))
        if r['blocked']:
            print('  (%d linked variables have no evaluable equation and were held fixed)' % r['blocked'])
        print('\n%-26s %12s %9s  %s' % ('variable', 'largest effect', '%', 'when'))
        for n, v, p, lab in r['top'][:args.n]:
            print('%-26s %12s %9s  %s' % (n, fmt(v), fpct(math.copysign(p, v)) if p is not None else 'n/a', lab))
        return
    shocks = M.shock_list()[:args.n]
    print('Influence of each scenario shock (its own A->B change only), largest effect over %s..%s:\n'
          % (M.labels[M.ws], M.labels[M.we]))
    print('%-24s %4s %8s %8s %6s %7s %8s  %s' % ('shock', 'type', 'linked', 'moved', '>=1%', '0.1-1%', '<0.1%', 'most affected'))
    for x in shocks:
        try:
            r = M.influence(x, None, args.thr)
        except EvalError as e:
            print('%-24s  (%s)' % (x, e))
            continue
        top = ', '.join('%s %s' % (n, fpct(math.copysign(p, v)) if p is not None else '') for n, v, p, _ in r['top'][:3])
        lab = x + (' (add-factor)' if r['mode'] == 'addfactor' and M.kind(x) != 'F' else '')
        print('%-24s %4s %8d %8d %6d %7d %8d  %s' % (lab, M.kind(x), r['reach'], r['moved'], r['ge1'], r['b01'], r['b001'], top))


def cmd_attribute(M, args):
    y = _norm(M, args.y)
    res, joint, gap = M.attribute(y)
    i = max(j for j, g in enumerate(gap) if g == g)
    g = gap[i]
    print('%s: gap B-A at %s = %s. Split across the scenario shocks upstream of it:' % (y, M.labels[M.ws + i], fmt(g)))
    res.sort(key=lambda r: -abs(r[2][i]) if r[2][i] == r[2][i] else 0)
    shown = 0
    for kind, s, e in res:
        if abs(e[i]) < 1e-9 * max(1.0, abs(g)):
            continue
        lab = s if kind == 'data' else '%s%s' % (M.af_label(s), (' (%s)' % M.af[s]) if s in M.af else '')
        print('  %s %-12s %s  [%s]' % (fsh(e[i] / g if abs(g) > 1e-12 else None), fmt(e[i]), lab,
                                       ('set exogenously by the modeller' if s in M.exog else KIND_TEXT.get(M.kind(s), ''))
                                       if kind == 'data' else ('equation differs' if s in M.eq_status else 'add-factor / residual')))
        shown += 1
        if shown >= args.n:
            break
    other = g - sum(e[i] for _, _, e in res if e[i] == e[i])
    print('  %s %-12s (interaction between shocks)' % (fsh(other / g if abs(g) > 1e-12 else None), fmt(other)))
    if abs(joint[i] - g) > 1e-6 * max(1.0, abs(g)):
        print('  note: re-solving with all shocks gives %s vs actual gap %s (model fit difference)' % (fmt(joint[i]), fmt(g)))
