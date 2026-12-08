"""Everything the HTML report shows, computed and packed as JSON (build_data), plus the group maps."""
import csv
import datetime
import re
import sys
import time
from collections import Counter, defaultdict

from engine.formulas import EvalError
from engine.equations import _drop_error_terms
from engine.graph import _scc_order, compute_groups
from engine.fmt import _r
from engine.build import _expand_focus
from compare.importance import aggregate_importance, compute_importance, compute_importance_fast
from compare.summary import build_summary


def check_equations(M):
    """One row per equation that cannot be used (or only partly), with the reason."""
    rows = []
    allnames = set(M.a) | set(M.b)
    for n in sorted(M.eqs):
        eq = M.eqs[n]
        differs = 'yes' if n in M.differs else ('no' if n in allnames else 'not in data')
        cat = detail = ''
        if n not in allnames:
            cat, detail = 'variable not in the data', 'the equation defines %s, but no series by that name was loaded' % n
        elif not eq.evaluable:
            w = eq.why or ''
            if 'specification' in w:
                cat, detail = 'specification only', 'estimation spec (e.g. "ls y c x") with no coefficients'
            elif 'coefficient' in w:
                cat, detail = 'coefficients not substituted', 'contains C(i); export the equation with substituted coefficients'
            else:
                cat, detail = 'could not parse', w.replace('could not parse: ', '')
        else:
            d = M.dyn(n)
            err = d.get('error') if d else 'no result'
            if err:
                m = re.search(r'unsupported function (\S+)', err)
                m2 = re.search(r'series (\S+) is not in the data', err)
                if m:
                    cat, detail = 'unsupported function', m.group(1)
                elif m2:
                    cat, detail = 'input series missing from the data', m2.group(1)
                elif 'missing values' in err:
                    cat, detail = 'equation gives missing values', err
                else:
                    cat, detail = 'evaluation error', err
            else:
                # partly missing: the equation gives NA in quarters where the data has a value
                try:
                    ra = M.resid(n, 'a')
                    a = M.series(n, 'a')
                    bad = [M.labels[M.ws + i] for i, v in enumerate(ra)
                           if v != v and a[M.ws + i] == a[M.ws + i]]
                except EvalError:
                    bad = []
                if bad:
                    cat = 'missing values in some quarters (warning; still used)'
                    detail = '%d quarter(s): %s%s' % (len(bad), ', '.join(bad[:4]), ' ...' if len(bad) > 4 else '')
        if cat:
            rows.append([n, M.desc.get(n, ''), differs, cat, detail, eq.source, eq.text[:500]])
    return rows


def write_check(M, path, quiet=False):
    rows = check_equations(M)
    with open(path, 'w', newline='', encoding='utf-8') as f:
        w = csv.writer(f)
        w.writerow(['variable', 'description', 'differs_between_scenarios', 'reason', 'detail', 'file', 'equation'])
        w.writerows(rows)
    if not quiet:
        cnt = Counter(r[3] for r in rows)
        print('%d of %d equations cannot be used fully; list written to %s' % (len(rows), len(M.eqs), path),
              file=sys.stderr)
        for k, v in cnt.most_common():
            print('   %6d  %s' % (v, k), file=sys.stderr)
        fn = Counter(r[4] for r in rows if r[3] == 'unsupported function')
        if fn:
            print('   unsupported functions: ' + ', '.join('%s (%d)' % kv for kv in fn.most_common(12)), file=sys.stderr)
        miss = Counter(r[4] for r in rows if r[3] == 'input series missing from the data')
        if miss:
            print('   missing inputs, most used: ' + ', '.join('%s (%d)' % kv for kv in miss.most_common(8)), file=sys.stderr)
    return rows


# --------------------------------------------------------------------------
# HTML report (static file) and local server mode


# --------------------------------------------------------------------------


def _vals_payload(M, n, es):
    a, b = M.series(n, 'a'), M.series(n, 'b')
    if a is None:
        return None
    return [[_r(v) for v in a[es:M.we + 1]], [_r(v) for v in b[es:M.we + 1]]]


def _dec_payload(M, n):
    d = M.dyn(n, periods=True)
    if not d:
        return None
    if 'error' in d:
        return {'err': d['error']}
    cols = [[k, [_r(v, 5) for v in d['contrib'][k]]]
            for k in sorted(d['contrib'], key=lambda k: -abs(d['end'][k]))]
    return {'gap': [_r(v, 6) for v in d['gap']], 'cols': cols,
            'af': [_r(v, 5) for v in d['af']] if d['af'] else None,
            'afn': d['af_name'], 'int': [_r(v, 5) for v in d['inter']], 'iend': d['iend'],
            'afs': _r(d['af_share'], 3)}


def _af_rows(M):
    rows = []
    for n in M.ranked():
        if n not in M.eqs or not M.eqs[n].evaluable:
            continue
        d = M.dyn(n)
        if not d or 'error' in d:
            continue
        afn = d['af_name']
        afc = None
        st = M.stats.get(afn) if afn else None
        if st and st['differs']:
            afc = [_r(st['dmax']), M.labels[st['tmax']]]
        rows.append([n, M.desc.get(n, ''), afn or '', afc, _r(d['af_share'], 3),
                     [_r(v, 5) for v in d['pgap']], [_r(v, 5) for v in d['pf']],
                     [_r(v, 5) for v in d['paf']] if d['paf'] else None])
    return rows


def _groups_payload(nodes, M, boxes=40, by_geo=False):
    idx = {n: i for i, n in enumerate(nodes)}
    par = [[idx[p] for p in M.parents.get(n, ()) if p in idx] for n in nodes]
    t = time.time()
    g = compute_groups(nodes, par, geo=(M.geo if getattr(M, 'geo_codes', None) else None), boxes=boxes, by_geo=by_geo,
                       desc=(getattr(M, 'desc', None) or {}).get)

    def depth(ts):
        return 1 + max((depth(x['ch']) for x in ts if x.get('ch')), default=0) if ts else 0
    # add-factor series that nothing links to: left out of the maps and the table (shown with their variable)
    used = {u for ps in par for u in ps}
    sufs = list(getattr(M, 'af_suffixes', None) or ['_A'])
    names = set(nodes)

    def is_af(n):
        if n in getattr(M, 'af_series', ()):
            return True
        for sf in sufs:
            bases = ([n[:-len(sf)]] if n.endswith(sf) else []) + [n.replace(sf + sep, sep, 1) for sep in ('.', '_') if sf + sep in n]
            if any(b and b != n and b in names for b in bases):
                return True
        return False
    g['af'] = [i for i, n in enumerate(nodes) if not par[i] and i not in used and is_af(n)]
    if M.verbose:
        print('Groups: %d top groups, %d levels, at most %d boxes per view, in %.1fs'
              % (len(g['tree']), depth(g['tree']), g['boxes'], time.time() - t), file=sys.stderr)
    return g


def _loop_ids(nodes, M):
    """For each report node, the id of its loop (strongly connected component); ids run upstream to downstream."""
    idx = set(nodes)
    preds = {n: [p for p in M.parents.get(n, ()) if p in idx and p != n] for n in nodes}
    comps = _scc_order(list(nodes), preds)
    cid = {}
    for ci, c in enumerate(comps):
        for n in c:
            cid[n] = ci
    return [cid[n] for n in nodes]


def _layers_data(args, nodes, M=None):
    """Layers per report node (aligned with D.nodes), plus the next step of each longest chain."""
    L = getattr(args, 'layers', None)
    if not L:
        return None
    names, label = getattr(args, 'layers_area', (None, None))
    z = (0, None, None, None, 1)
    nx, nxa = {}, {}
    for n in nodes:
        for k, dct in ((2, nx), (3, nxa)):
            cur, guard = n, 0
            while cur not in dct and guard < 80:
                nxt = L.get(cur, z)[k]
                if not nxt:
                    break
                dct[cur] = nxt
                cur, guard = nxt, guard + 1
    extra = sorted({v for v in list(nx.values()) + list(nxa.values())} - set(nodes))
    return {'d': [L.get(n, z)[0] for n in nodes], 'da': [L.get(n, z)[1] for n in nodes],
            'lp': [L.get(n, z)[4] for n in nodes], 'nx': nx, 'nxa': nxa,
            'xd': {n: [L[n][0], L[n][1]] for n in extra if n in L},
            'cid': _loop_ids(nodes, M) if M is not None else None,
            'grp': _groups_payload(nodes, M, getattr(args, 'map_boxes', 40), getattr(args, 'map_geo', False)) if M is not None else None,
            'area': names, 'label': label, 'out': getattr(args, 'area_out', None),
            'max': max((v[0] for v in L.values()), default=0),
            'nall': len(L), 'pruned': bool(getattr(args, 'target', None))}


def build_data(M, args, eqstats, serve=False):
    t0 = time.time()
    ranked = M.ranked()
    labels = M.labels
    es = max(0, M.ws - args.context)
    we = M.we
    per = labels[es:we + 1]

    def log(msg):
        if M.verbose:
            print(msg, file=sys.stderr)

    focus = _expand_focus(M, args.focus)
    todo = [n for n in ranked if n in M.eqs and M.eqs[n].evaluable][:args.max_decomp]
    for i, n in enumerate(todo):
        M.dyn(n)
        if M.verbose and i and i % 2000 == 0:
            log('  analysed %d / %d equations ...' % (i, len(todo)))
    log('  driver contributions: %d equations in %.1fs' % (len(todo), time.time() - t0))

    nodes = sorted(set(M.a) | set(M.b) | set(M.eqs) | set(M.children))
    nidx = {n: i for i, n in enumerate(nodes)}
    par = [[nidx[p] for p in M.parents.get(n, []) if p in nidx] for n in nodes]

    rows = []
    for n in ranked:
        s = M.stats[n]
        rows.append([n, M.desc.get(n, ''), M.geo(n), _r(s['score'], 4), _r(s['dmax']), _r(s['pmax'], 4),
                     _r(s['dend']), _r(s['pend'], 4), labels[s['first']] if s['first'] is not None else '',
                     M.kind(n), M.change_class(n)])
    entry = [[n, M.kind(n)] for n in M.entry_points()]

    emb, seen = [], set()

    def add(n):
        if n not in seen and (n in M.a or n in M.b):
            seen.add(n)
            emb.append(n)
    emb_n = str(args.embed).lower()
    if emb_n == 'all' or (emb_n == 'auto' and len(ranked) <= 5000):
        args.embed = 10 ** 9
    elif emb_n == 'auto':
        args.embed = 1500
    else:
        args.embed = int(emb_n)
    for n in focus:
        add(n)
    for n, _ in entry[:args.embed]:
        add(n)
    for n in ranked[:args.embed]:
        add(n)
    for n in list(emb)[:args.embed]:
        d = M.dyn(n)
        if d and 'error' not in d:
            for k, _ in sorted(d['end'].items(), key=lambda kv: -abs(kv[1]))[:8]:
                add(k)
            if d['af_name']:
                add(d['af_name'])
    vals = {n: _vals_payload(M, n, es) for n in emb}
    dec = {}
    for n in emb:
        p = _dec_payload(M, n)
        if p:
            dec[n] = p
    esh, afsh, eshp, afshp, eshw, afshw = {}, {}, {}, {}, {}, {}
    pg = {}
    for n in M.differs:  # gap in % of A, every quarter of the window
        a, b = M.series(n, 'a'), M.series(n, 'b')
        pg[n] = [_r((b[t] - a[t]) / abs(a[t]) * 100, 3) if (a[t] == a[t] and b[t] == b[t] and a[t]) else None
                 for t in range(M.ws, M.we + 1)]
    for n, d in M._dd.items():
        if not d or 'error' in d or n not in nidx:
            continue
        esh[str(nidx[n])] = [[nidx[k], _r(v, 3)] for k, v in d['shares'].items() if k in nidx and v is not None]
        ps = d.get('pshare')
        if ps:
            eshp[str(nidx[n])] = [[nidx[k], v] for k, v in ps.items() if k in nidx and any(x is not None for x in v)]
        if d['af_changed'] and d['af_share_end'] is not None:
            afsh[str(nidx[n])] = _r(d['af_share_end'], 3)
        if d.get('pafshare'):
            afshp[str(nidx[n])] = d['pafshare']
        if 'contrib' in d:  # whole-window split (same as importance): w_k = sum_t C_k,t g_t / sum_t g_t^2
            gg = [v if v == v else 0.0 for v in d['gap']]
            g2 = sum(v * v for v in gg)
            if g2:
                ww = [[nidx[k], _r(sum((c if c == c else 0.0) * x for c, x in zip(cs, gg)) / g2, 4)]
                      for k, cs in d['contrib'].items() if k in nidx]
                if ww:
                    eshw[str(nidx[n])] = ww
                if d.get('af'):
                    afshw[str(nidx[n])] = _r(sum((c if c == c else 0.0) * x for c, x in zip(d['af'], gg)) / g2, 4)
    reach = M.reach_counts() if M.has_eqs else {}
    infl = {}
    if M.has_eqs and args.influence_n > 0:
        t1 = time.time()
        for x in M.shock_list()[:args.influence_n]:
            try:
                r = M.influence(x, None)
            except EvalError:
                continue
            r['top'] = [[n, _r(v), _r(p, 4), lab] for n, v, p, lab in r['top']]
            infl[x] = r
        log('  influence of %d scenario shocks in %.1fs' % (len(infl), time.time() - t1))
    summ = build_summary(M, args, log) if M.has_eqs and getattr(args, 'summary_n', 8) > 0 else None
    imp_payload = None
    if M.has_eqs and getattr(args, 'importance', True):
        if getattr(args, 'imp_pre', None):
            res, share, targets = args.imp_pre
        elif getattr(args, 'importance_method', 'fast') == 'exact':
            res, share, targets = compute_importance(M, getattr(args, 'max_shocks', 0), summ['keys'] if summ else None, log)
        else:
            res, share, targets = compute_importance_fast(M, summ['keys'] if summ else None, log)
        imp_payload = {
            'n_targets': len(targets),
            'shocks': [[r['id'], r['type'], r['desc'], _r(r['w_all'], 4), _r(r['w_concept'], 4),
                        _r(r['w_key'], 4) if r['w_key'] is not None else None, r['n10'], r['n50'], r['reach'],
                        [[y, _r(v, 3)] for y, v in r['top']]] for r in res.values()],
            'by_var': {y: [[sid, _r(v, 3)] for sid, v in sorted(d.items(), key=lambda kv: -abs(kv[1]))[:6]]
                       for y, d in share.items()},
            'geo': {}}
        if len(M.geo_codes) >= 2:
            groups = defaultdict(list)
            for y in targets:
                groups[M.geo(y) or '(none)'].append(y)
            for g, ys in groups.items():
                rg = aggregate_importance(M, share, ys, summ['keys'] if summ else None)
                top = sorted(rg.values(), key=lambda r: -abs(r['w_concept']))[:100]
                imp_payload['geo'][g] = {'n': len(ys), 'rows': [[r['id'], _r(r['w_all'], 4), _r(r['w_concept'], 4), r['n10'], r['n50'],
                                                                 [[y, _r(v, 3)] for y, v in r['top'][:3]]] for r in top]}
    eqt = {n: M.eqs[n].text[:700] for n in nodes if n in M.eqs and (n in seen or n in M.differs)}
    eqdiff = []
    if M.eqs_b_all is not None:
        import difflib
        for n, st in sorted(M.eq_status.items()):
            ta = M.eqs[n].text if (st != 'only_b' and n in M.eqs) else ''
            if st == 'only_b':
                ta = ''
            tb = M.eqs_b_all[n].text if n in M.eqs_b_all else ''
            if st == 'only_a' and n in M.exog:
                ta = M.exog[n].text
            def split(t):   # main formula / error-term options (not compared, shown in grey)
                main, brl = _drop_error_terms(t)
                br = ' '.join(brl)
                return re.findall(r'\s+|[\w.$@%#]+|\S', main), br
            ra, bra = split(ta)
            rb, brb = split(tb)
            ka = [x.upper() for x in ra if not x.isspace()]
            kb = [x.upper() for x in rb if not x.isspace()]
            ia = [i for i, x in enumerate(ra) if not x.isspace()]
            ib = [i for i, x in enumerate(rb) if not x.isspace()]
            fa, fb = [0] * len(ra), [0] * len(rb)
            sm = difflib.SequenceMatcher(a=ka, b=kb, autojunk=False)
            for op, i1, i2, j1, j2 in sm.get_opcodes():
                if op != 'equal':
                    for k in range(i1, i2):
                        fa[ia[k]] = 1
                    for k in range(j1, j2):
                        fb[ib[k]] = 1

            def pack(tokens, flags, br):
                out = []
                for t, f in zip(tokens, flags):
                    if out and out[-1][1] == f:
                        out[-1][0] += t
                    else:
                        out.append([t, f])
                if br:
                    out.append(['   ' + br, 2])
                return out
            da, db = pack(ra, fa, bra), pack(rb, fb, brb)
            stt = M.stats.get(n)
            eqdiff.append([n, st, da, db, _r(stt['pend'], 4) if stt and stt['differs'] else None, M.desc.get(n, '')])
    for n, e in M.exog.items():
        eqt[n] = e.text[:700]
    why = {n: M.eqs[n].why for n in eqt if n in M.eqs and M.eqs[n].why}

    geo_rows, stem_rows = [], []
    if len(M.geo_codes) >= 2:
        def grp_ok(n):  # add-factor series are counted through the variable they adjust
            return not (M.has_eqs and M.kind(n) == 'F')
        g_all, s_all = Counter(), defaultdict(set)
        g_cls, s_cls = defaultdict(lambda: defaultdict(list)), defaultdict(lambda: defaultdict(list))
        for n in M.common:
            if not grp_ok(n):
                continue
            g_all[M.geo(n)] += 1
            s_all[M.stem(n)].add(M.geo(n))
        for n in M.differs:
            if not grp_ok(n):
                continue
            c = M.change_class(n) or 'D'
            g_cls[M.geo(n)][c].append(n)
            s_cls[M.stem(n)][c].append(n)

        def med(xs):
            xs = sorted(xs)
            return xs[len(xs) // 2] if xs else None

        def top(cl):
            ns = cl['D'] or cl['U'] or cl['M']
            return sorted(ns, key=lambda n: -M.stats[n]['score'])[:5]
        for g, cl in g_cls.items():
            geo_rows.append([g, len(cl['D']), len(cl['M']), len(cl['U']), g_all[g],
                             _r(med([M.stats[n]['score'] for n in cl['D']]), 3), top(cl)])
        geo_rows.sort(key=lambda r: (-r[1], -r[2]))
        for st, cl in s_cls.items():
            pm = [abs(M.stats[n]['pend']) for n in cl['D'] if M.stats[n]['pend'] == M.stats[n]['pend']]
            tp = top(cl)
            stem_rows.append([st, len(cl['D']), len(cl['M']), len(cl['U']), len(s_all[st]), _r(med(pm), 3),
                              _r(max([M.stats[n]['score'] for n in cl['D']] or [0]), 3), tp, M.desc.get(tp[0], '')])
        stem_rows.sort(key=lambda r: (-r[1], -r[2]))

    data = {
        'meta': {'a': M.A.label, 'b': M.B.label, 'ws': labels[M.ws], 'we': labels[M.we],
                 'first': labels[0], 'last': labels[-1], 'ppy': M.ppy,
                 'n_common': len(M.common), 'n_diff': len(M.differs),
                 'n_only_a': len(M.only_a), 'n_only_b': len(M.only_b),
                 'eqs': dict(eqstats) if eqstats else None, 'has_eqs': M.has_eqs,
                 'generated': datetime.datetime.now().strftime('%Y-%m-%d %H:%M'),
                 'open': getattr(args, 'open_view', None),
                 'target_exog': bool(getattr(args, 'target_exog', False)),
                 'adj_thr': M.adj_threshold, 'embedded': len(emb), 'serve': serve,
                 'af_suffix': ','.join(M.af_suffixes), 'n_af': len(M.af_series), 'geo_sep': M.geo_sep,
                 'exog': sorted(M.exog)},
        'per': per, 'wsi': M.ws - es,
        'rows': rows, 'entry': entry, 'nodes': nodes, 'par': par,
        'layers': _layers_data(args, nodes, M),
        'vals': vals, 'dec': dec, 'esh': esh, 'afsh': afsh, 'eshp': eshp, 'afshp': afshp, 'eshw': eshw, 'afshw': afshw, 'pg': pg,
        'reach': [reach.get(n, 0) for n in nodes], 'infl': infl,
        'summary': summ,
        'imp': imp_payload, 'eqt': eqt, 'why': why, 'eqdiff': eqdiff,
        'eqstat': dict(M.eq_status),
        'afmap': {k: v for k, v in M.af.items()},
        'afrows': _af_rows(M) if M.has_eqs else [],
        'geo': geo_rows, 'stem': stem_rows,
        'only_a': M.only_a[:500], 'only_b': M.only_b[:500],
        'desc': {n: M.desc[n] for n in nodes if n in M.desc and n not in M.differs},
    }
    log('  report data built in %.1fs (%d series with full detail)' % (time.time() - t0, len(emb)))
    return data, es
