"""The calculation: which drivers and results you mean, and each driver's contribution to each
result, by re-solving the equations (see impact/cli.py for the method)."""
import fnmatch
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
        if tok.startswith('AF:'):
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
    if x.startswith('AF:'):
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


def explain(M, driver_tokens, result_tokens, hold=True, say=lambda m: None):
    t0 = time.time()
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
            label = 'add-factor on ' + base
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
        if y.startswith('AF:'):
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
    contrib = {y: [] for y in R}

    def run(d, free=None):
        """Re-solve with driver d at B; the other drivers held at A (except `free`, a result that is
        itself a driver: on its own slide it must move)."""
        b = d['base']
        ov = {k: v for k, v in held.items() if k != b and k != free}
        sub = reach(b, ov)
        if d['kind'] == 'var':
            ov[b] = M.series(b, 'b')
            return M.simulate([n for n in sub if _ev(M, n) and n not in ov], override=ov)
        return M.simulate([n for n in sub if _ev(M, n) and n not in ov], override=ov, resid_b={b})

    say('  setup: %.1fs' % (time.time() - t0))
    for i, d in enumerate(D):
        b = d['base']
        t1 = time.time()
        try:
            sim = run(d)
        except EvalError as e:
            notes.append('%s: could not be solved (%s)' % (d['label'], e))
            sim = {}
        for y in R:
            if b == y and d['kind'] == 'var':
                contrib[y].append(None)          # a result cannot explain itself
                continue
            s2 = sim
            if y in held and y != b:             # the result is also a driver: here it is free to move
                try:
                    s2 = run(d, free=y)
                except EvalError:
                    s2 = {}
            yy = path(s2, y)
            contrib[y].append([yy[t] - by[y][t] for t in rng])
        say('  %s: %.1fs' % (d['label'], time.time() - t1))
        d['up'] = [y for y in R if (b in anc[y] and b != y) or (d['kind'] == 'af' and b in anc[y])]
    ov = {d['base']: M.series(d['base'], 'b') for d in D if d['kind'] == 'var'}
    rb = {d['base'] for d in D if d['kind'] == 'af'}
    sim = M.simulate([n for n in nodes if n not in ov], override=ov, resid_b=rb)
    out = []
    for y in R:
        a, bb = M.series(y, 'a'), M.series(y, 'b')
        gap = [bb[t] - a[t] for t in rng]
        s2 = sim
        if y in ov:                               # the result is also a driver: all the others at B, it moves
            s2 = M.simulate([n for n in nodes if n not in ov or n == y],
                            override={k: v for k, v in ov.items() if k != y}, resid_b=rb)
        yy = path(s2, y)
        joint = [yy[t] - by[y][t] for t in rng]
        csum = [sum((c[j] if c is not None and c[j] == c[j] else 0.0) for c in contrib[y]) for j in range(len(gap))]
        res = {'name': y, 'desc': M.desc.get(y, ''),
               'a': [_num(a[t]) for t in rng], 'gap': [_num(v) for v in gap],
               'c': [None if c is None else [_num(v) for v in c] for c in contrib[y]],
               'others': [_num(g - j) for g, j in zip(gap, joint)],
               'inter': [_num(j - s) for j, s in zip(joint, csum)],
               'fit': _num(max([abs(by[y][t] - a[t]) / (1.0 + abs(a[t])) for t in rng
                                if by[y][t] == by[y][t] and a[t] == a[t]] or [0.0]), 3)}
        out.append(res)
    return {'periods': [M.labels[t] for t in rng], 'drivers': D, 'results': out, 'notes': notes, 'hold': hold,
            'a': _lab(M.A), 'b': _lab(M.B),
            'seconds': round(time.time() - t0, 2), 'nodes': len(nodes)}


def write_csv(data, path):
    import csv
    with open(path, 'w', newline='', encoding='utf-8') as f:
        w = csv.writer(f)
        w.writerow(['result', 'part', 'period', 'B - A', '% of A'])
        for r in data['results']:
            parts = [(d['label'], c) for d, c in zip(data['drivers'], r['c']) if c is not None]
            parts += [('others', r['others']), ('interaction', r['inter']), ('total (B - A)', r['gap'])]
            for lab, vals in parts:
                for p, v, a in zip(data['periods'], vals, r['a']):
                    w.writerow([r['name'], lab, p, '' if v is None else v,
                                '' if v is None or not a else _num(v / abs(a) * 100)])


def _lab(S):
    return getattr(S, 'label', None) or getattr(S, 'name', None) or '?'
