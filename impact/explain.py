"""The calculation: which drivers and results you mean, and each driver's contribution to each
result, by re-solving the equations (see impact/cli.py for the method)."""
import fnmatch
from array import array
import os
import re
import time

from engine.formulas import EvalError
from engine.fmt import _r


def split_tokens(items):
    """Names from strings or files: comma, semicolon, space or new-line separated; '#' starts a comment."""
    out = []
    for it in items or ():
        if isinstance(it, str) and os.path.isfile(it):
            with open(it, 'r', encoding='utf-8-sig', errors='replace') as f:
                it = f.read()
        for line in str(it).splitlines():
            line = line.split('#', 1)[0]
            for tok in re.split(r'[\s,;]+', line):
                tok = tok.strip().strip('"\'').upper()
                if tok:
                    out.append(tok)
    return out


def all_names(M):
    return set(M.a) | set(M.b) | set(M.eqs) | set(M.exog)


def expand(M, tokens, skip_af=False):
    """Tokens -> names, in the order typed. Returns (names, unmatched tokens).
    skip_af: wildcards and geography codes leave out add-factor series (FHPI.* gives no FHPI.ICA_A slide)."""
    names = all_names(M)
    out, seen, miss = [], set(), []
    for tok in tokens:
        if tok.startswith(('AF:', 'EQ:')):
            hit = [tok] if tok[3:] in names else []
        elif any(c in tok for c in '*?['):
            hit = sorted(n for n in names if fnmatch.fnmatchcase(n, tok))
        elif tok in names:
            hit = [tok]
        else:
            code = tok.lstrip('._')
            hit = sorted(n for n in names if n.endswith('.' + code) or n.endswith('_' + code))
        if skip_af and len(hit) > 1 or skip_af and hit and hit[0] != tok:
            hit = [n for n in hit if M._base_name(n) == n]
        if not hit:
            miss.append(tok)
        for n in hit:
            if n not in seen:
                seen.add(n)
                out.append(n)
    return out, miss


def _ev(M, n):
    return n in M.eqs and M.eqs[n].evaluable


def driver_kind(M, x):
    """('af', base) for an add-factor, ('var', x) for a variable or assumption, None if unusable."""
    if x.startswith(('AF:', 'EQ:')):
        b = x[3:]
        return ('af', b) if _ev(M, b) else None
    if _ev(M, x):
        return ('var', x)
    b = M._base_name(x)
    if b != x and _ev(M, b):
        return ('af', b)
    sep = M.geo_sep
    for suf in getattr(M, 'af_suffixes', ()) or ('_A',):
        if sep and sep in x:                      # STEM_A.GEO -> STEM.GEO
            st, g = x.rsplit(sep, 1)
            if st.endswith(suf) and _ev(M, st[:-len(suf)] + sep + g):
                return ('af', st[:-len(suf)] + sep + g)
    if x in M.a or x in M.b:
        return ('var', x)
    return None


def _num(v, sig=6):
    return _r(v, sig)


SHAPLEY_EXACT = 8      # up to this many drivers the Shapley split is exact (2^n runs); beyond, sampled orders
SHAPLEY_RUNS = 400     # about this many runs per result when sampling


def explain(M, driver_tokens, result_tokens, hold=True, say=lambda m: None, method='shapley'):
    """Each driver's part of each result's change B - A.
    method 'shapley': the parts add up exactly to all drivers together (interactions shared fairly: the
    average, over every order of switching the drivers from A to B, of what each one adds); 'one': each
    driver alone (others held at A), with what does not add up shown as interaction."""
    t0 = time.time()
    M.__dict__.setdefault('unsettled', [])
    del M.unsettled[:]
    drivers, dmiss = expand(M, driver_tokens)
    results, rmiss = expand(M, result_tokens, skip_af=True)
    notes = []
    if dmiss:
        notes.append('Drivers not found: ' + ', '.join(dmiss))
    if rmiss:
        notes.append('Results not found: ' + ', '.join(rmiss))
    D = []
    for x in drivers:
        k = driver_kind(M, x)
        if k is None:
            notes.append('%s: has no data and no equation that can be solved; left out' % x)
            continue
        kind, base = k
        if kind == 'af':
            changed = bool(M.resid_changed(base))
            label = ('equation of %s (as in B)' % base) if getattr(M, 'eq_status', {}).get(base) in (
                'changed', 'only_a', 'only_b') else 'add-factor on ' + base
        else:
            sa, sb = M.series(base, 'a'), M.series(base, 'b')
            changed = sa is not None and sb is not None and any(
                p == p and q == q and abs(q - p) > M.tol * max(1.0, abs(p)) for p, q in
                zip(sa[M.ws:M.we + 1], sb[M.ws:M.we + 1]))
            label = base
        D.append({'id': x, 'kind': kind, 'base': base, 'label': label, 'changed': changed,
                  'desc': M.desc.get(base, '')})
    # the same variable twice (FC$.IUSA and its add-factor are different drivers; FC$.IUSA_A and AF:FC$.IUSA are not)
    uniq, seen = [], set()
    for d in D:
        key = (d['kind'], d['base'])
        if key not in seen:
            seen.add(key)
            uniq.append(d)
    D = uniq
    R = []
    for y in results:
        if y.startswith(('AF:', 'EQ:')):
            continue
        if M.series(y, 'a') is None or M.series(y, 'b') is None:
            notes.append('%s: not in both scenarios; left out' % y)
            continue
        R.append(y)
    if not D or not R:
        return {'error': 'Nothing to explain: %s.' % ('no usable driver' if not D else 'no usable result'),
                'notes': notes}
    rng = range(M.ws, M.we + 1)
    anc = {y: M.ancestors(y) | {y} for y in R}
    ANC = set().union(*anc.values())
    held = {d['base']: M.series(d['base'], 'a') for d in D if d['kind'] == 'var'} if hold else {}

    def reach(b, stop):
        """What driver b can move, towards the results: downstream of b inside ANC, not passing
        through `stop` (drivers held fixed)."""
        seen, q = {b}, [b]
        while q:
            u = q.pop()
            for v in M.children.get(u, ()):
                if v not in seen and v in ANC and v not in stop:
                    seen.add(v)
                    q.append(v)
        return seen

    # only what the drivers can reach needs solving; the rest stays at its scenario-A data
    U = set()
    for d in D:
        U |= reach(d['base'], ())
    nodes = [n for n in U if _ev(M, n)]
    say('Solving %d equations (of %d upstream of the results) for %d result(s) and %d driver(s) ...'
        % (len(nodes), sum(1 for n in ANC if _ev(M, n)), len(R), len(D)))
    # The reference is scenario A itself: with everything at A the equations give back the A data exactly
    # (their add-factors are worked out from it), so there is no need to solve for it.
    base = {}

    def path(sim, y):
        s = sim.get(y)
        if s is None:
            s = base.get(y)
        if s is None:
            s = M.series(y, 'a')
        return s

    by = {y: path(base, y) for y in R}
    n = len(D)
    # a driver whose B path has holes in the window: A's value is used there (so one hole cannot spoil a result)
    bpath = {}
    for d in D:
        if d['kind'] != 'var':
            continue
        sa, sb = M.series(d['base'], 'a'), M.series(d['base'], 'b')
        if sb is None:
            bpath[d['base']] = sa
            notes.append('%s is not in scenario B: it does not change' % d['label'])
            continue
        holes = [t for t in rng if sb[t] != sb[t] and sa is not None and sa[t] == sa[t]]
        if holes:
            sb = array('d', sb)
            for t in holes:
                sb[t] = sa[t]
            notes.append('%s has no value in B in %d period%s (%s%s): A\'s value is used there'
                         % (d['label'], len(holes), '' if len(holes) == 1 else 's', M.labels[holes[0]],
                            ' ...' if len(holes) > 1 else ''))
        bpath[d['base']] = sb
    vb = {d['base'] for d in D if d['kind'] == 'var'}
    for d in D:
        if d['kind'] == 'af' and d['base'] in vb:
            notes.append('%s and %s are both listed: they move the same variable, so they share its change '
                         '(with the fair split, half each where they overlap)' % (d['base'], d['label']))
    cache = {}

    def value(S, free=None):
        """The results with the drivers in S at B and the other listed drivers held at A (with hold off:
        left to respond), everything else at A. `free`: a result that is itself a driver moves."""
        key = (S, free)
        if key in cache:
            return cache[key]
        ov = {k: v for k, v in held.items() if k != free and all(D[i]['base'] != k for i in S)}
        rb = set()
        sub = set()
        for i in S:
            d = D[i]
            sub |= reach(d['base'], ov)
            if d['kind'] == 'var':
                ov[d['base']] = bpath.get(d['base'], M.series(d['base'], 'b'))
            else:
                rb.add(d['base'])
        sim = {}
        if S:
            try:
                sim = M.simulate([x for x in sub if _ev(M, x) and x not in ov], override=ov, resid_b=rb)
            except EvalError as e:
                notes.append('could not be solved with %s at B (%s)' % (', '.join(D[i]['label'] for i in S), e))
        cache[key] = sim
        return sim

    def vy(S, y, free=None):
        if not S:
            return [0.0] * len(rng)
        yy = path(value(S, free), y)
        return [yy[t] - by[y][t] for t in rng]

    method = method if method in ('one', 'shapley') else 'shapley'
    say('  setup: %.1fs' % (time.time() - t0))
    for d in D:
        b = d['base']
        d['up'] = [y for y in R if (b in anc[y] and b != y) or (d['kind'] == 'af' and b in anc[y])]
    sampled = 0

    def split(y, free=None):
        """Each driver's part of y's change, and all of them together."""
        nonlocal sampled
        idx = [i for i in range(n) if not (D[i]['kind'] == 'var' and D[i]['base'] == y)]
        full = frozenset(idx)
        joint = vy(full, y, free)
        T = len(rng)
        parts = {i: [0.0] * T for i in idx}
        if method == 'one' or len(idx) <= 1:
            for i in idx:
                parts[i] = vy(frozenset([i]), y, free)
        elif len(idx) <= SHAPLEY_EXACT:
            from itertools import combinations
            from math import factorial
            m = len(idx)
            for i in idx:
                others = [k for k in idx if k != i]
                acc = [0.0] * T
                for size in range(m):
                    w = factorial(size) * factorial(m - size - 1) / factorial(m)
                    for S in combinations(others, size):
                        S = frozenset(S)
                        a1, a0 = vy(S | {i}, y, free), vy(S, y, free)
                        for t in range(T):
                            acc[t] += w * (a1[t] - a0[t])
                parts[i] = acc
        else:                                  # many drivers: average over random orders (fixed seed)
            import random
            rnd = random.Random(12345)
            K = max(8, SHAPLEY_RUNS // len(idx))
            for _ in range(K):
                order = idx[:]
                rnd.shuffle(order)
                S, prev = frozenset(), [0.0] * T
                for i in order:
                    S = S | {i}
                    cur = vy(S, y, free)
                    for t in range(T):
                        parts[i][t] += (cur[t] - prev[t]) / K
                    prev = cur
            sampled = K
        return [parts.get(i) for i in range(n)], joint

    out = []
    for k, y in enumerate(R):
        t1 = time.time()
        a, bb = M.series(y, 'a'), M.series(y, 'b')
        gap = [bb[t] - a[t] for t in rng]
        free = y if y in held else None
        c, joint = split(y, free)
        if free is not None:                          # the result is also a driver: its own slot is empty
            c = [None if (D[i]['kind'] == 'var' and D[i]['base'] == y) else c[i] for i in range(n)]
        csum = [sum((ci[t] if ci is not None and ci[t] == ci[t] else 0.0) for ci in c) for t in range(len(gap))]
        noeq = not _ev(M, y)
        others = [g - j for g, j in zip(gap, joint)]
        inter = [j - s_ for j, s_ in zip(joint, csum)]

        def share(v, g, aa):
            if v is None or v != v or g != g:
                return None
            if abs(g) <= 1e-9 * (1.0 + abs(aa if aa == aa else 0.0)):
                return None                           # no real difference to split
            return v / g
        T = len(gap)
        aw = [a[t] for t in rng]
        sh = {'c': [None if ci is None else [_num(share(ci[t], gap[t], aw[t]), 8) for t in range(T)] for ci in c],
              'others': [_num(share(others[t], gap[t], aw[t]), 8) for t in range(T)],
              'inter': [_num(share(inter[t], gap[t], aw[t]), 8) for t in range(T)]}
        # over the whole window: sum of each part / sum of the difference, when the difference keeps one sign
        gs = [g for g in gap if g == g]
        one_sign = bool(gs) and (all(g >= 0 for g in gs) or all(g <= 0 for g in gs))
        G = sum(gs)
        win = None
        if one_sign and abs(G) > 1e-9 * (1 + sum(abs(x) for x in aw if x == x)):
            def tot(v):
                return sum(x for x, g in zip(v, gap) if x == x and g == g)
            win = {'c': [None if ci is None else _num(tot(ci) / G, 8) for ci in c],
                   'others': _num(tot(others) / G, 8), 'inter': _num(tot(inter) / G, 8)}
        res = {'name': y, 'desc': M.desc.get(y, ''),
               'a': [_num(a[t]) for t in rng], 'gap': [_num(v) for v in gap],
               'c': [None if ci is None else [_num(v) for v in ci] for ci in c],
               'others': [_num(v) for v in others], 'inter': [_num(v) for v in inter],
               'share': sh, 'share_window': win, 'one_sign': one_sign, 'noeq': noeq,
               'fit': _num(max([abs(by[y][t] - a[t]) / (1.0 + abs(a[t])) for t in rng
                                if by[y][t] == by[y][t] and a[t] == a[t]] or [0.0]), 3)}
        if noeq:
            notes.append('%s has no equation that can be computed (it is data or set by the modeller): its change '
                         'cannot be split, it all shows as "others"' % y)
        out.append(res)
        say('  %s: %.1fs' % (y, time.time() - t1))
    if M.unsettled:
        loops = sorted({', '.join(b[:4]) + (' ...' if len(b) > 4 else '') for b, _ in M.unsettled})
        notes.append('A same-period loop (%s) has no solution that could be found with some drivers at B '
                     '(e.g. it explodes), in %s%s: those periods are left blank'
                     % ('; '.join(loops[:3]), M.unsettled[0][1], ' and others' if len(M.unsettled) > 1 else ''))
    return {'periods': [M.labels[t] for t in rng], 'drivers': D, 'results': out, 'notes': notes, 'hold': hold,
            'method': method, 'sampled': sampled, 'runs': len(cache),
            'a': _lab(M.A), 'b': _lab(M.B),
            'seconds': round(time.time() - t0, 2), 'nodes': len(nodes)}


def write_csv(data, path):
    """Every part, per period: its size, as % of A, and its share of the difference B - A."""
    import csv
    with open(path, 'w', newline='', encoding='utf-8') as f:
        w = csv.writer(f)
        w.writerow(['result', 'part', 'period', 'B - A', '% of A', 'share of the difference (%)'])
        for r in data['results']:
            sh = r.get('share') or {}
            cs = sh.get('c') or [None] * len(r['c'])
            parts = [(d['label'], c, s) for d, c, s in zip(data['drivers'], r['c'], cs) if c is not None]
            parts += [('others', r['others'], sh.get('others')), ('interaction', r['inter'], sh.get('inter')),
                      ('total (B - A)', r['gap'], None)]
            for lab, vals, shares in parts:
                for t, (p, v, a) in enumerate(zip(data['periods'], vals, r['a'])):
                    s_ = shares[t] if shares else None
                    if lab.startswith('total') and r['gap'][t] is not None and s_ is None and \
                            (sh.get('others') or [None] * (t + 1))[t] is not None:
                        s_ = 1.0
                    w.writerow([r['name'], lab, p, '' if v is None else v,
                                '' if v is None or not a else _num(v / abs(a) * 100),
                                '' if s_ is None else _num(s_ * 100)])
            sw = r.get('share_window')
            if sw:
                for d, s_ in zip(data['drivers'], sw.get('c') or []):
                    if s_ is not None:
                        w.writerow([r['name'], d['label'], 'whole window', '', '', _num(s_ * 100)])
                for k, lab in (('others', 'others'), ('inter', 'interaction')):
                    if sw.get(k) is not None:
                        w.writerow([r['name'], lab, 'whole window', '', '', _num(sw[k] * 100)])


def _lab(S):
    return getattr(S, 'label', None) or getattr(S, 'name', None) or '?'
