"""Importance tab: which scenario shocks matter most (fast linear method and exact re-solves)."""
import time
from collections import Counter, defaultdict

from engine.formulas import EvalError
from engine.graph import _scc_order


def _pct_word(p):
    if p is None or p != p:
        return 'n/a'
    return '%+.2f%%' % p


def compute_importance(M, max_shocks=None, keys=None, log=lambda m: None):
    """Relative importance of every scenario shock.

    Shocks = changed exogenous variables (no equation, or set by the modeller) and changed add-factors.
    For each shock alone: re-solve every equation it feeds, with everything else at scenario A, and
    take its effect e_t on each variable. Its share of variable y's gap g_t over the whole window is
        share = sum_t e_t * g_t / sum_t g_t^2
    (the part of y's gap path that the shock reproduces). Shares of all shocks add up to ~1 for each
    variable (exactly 1 if the model is linear). Importance = weighted average of the shares over the
    variables that moved."""
    t0 = time.time()
    rng = range(M.ws, M.we + 1)
    shocks = []   # (id, kind, series)
    seen = set()
    for n in sorted(M.differs_any):
        if n in M.eqs and M.eqs[n].evaluable:
            continue
        if n in M.af_series and M.af_target(n):
            continue                      # counted through its equation's add-factor below
        if n in M.children or n in M.exog:
            shocks.append((n, 'data', n))
            seen.add(n)
    for n in sorted(M.eqs):
        if M.eqs[n].evaluable and n in M.differs_any:
            d = M.dyn(n)
            if d and 'error' not in d and d['af_changed']:
                shocks.append(('AF:' + n, 'addfactor', n))
    # cheap ones first, so a cap keeps the broad ones... rank by size of what they feed
    reach = M.reach_counts()
    if max_shocks and len(shocks) > max_shocks:
        shocks.sort(key=lambda x: -(reach.get(x[2], 0) + 1) * (M.stats.get(x[2], {}).get('score', 0) or 1))
        shocks = shocks[:max_shocks]
    targets = [n for n in M.differs if n in M.eqs and M.eqs[n].evaluable]
    tset = set(targets)
    gap = {}
    for y in targets:
        a, b = M.series(y, 'a'), M.series(y, 'b')
        gap[y] = [(b[t] - a[t]) if (a[t] == a[t] and b[t] == b[t]) else 0.0 for t in rng]
    g2 = {y: sum(v * v for v in g) for y, g in gap.items()}
    share = defaultdict(dict)    # y -> {shock: share}
    for k, (sid, kind, sname) in enumerate(shocks):
        if kind == 'data':
            nodes = M.descendants(sname)
            ev = [n for n in nodes if n in M.eqs and M.eqs[n].evaluable]
            try:
                sim = M.simulate(ev, override={sname: M.series(sname, 'b')})
            except EvalError:
                continue
        else:
            nodes = M.descendants(sname) | {sname}
            ev = [n for n in nodes if n in M.eqs and M.eqs[n].evaluable]
            try:
                sim = M.simulate(ev, resid_b={sname})
            except EvalError:
                continue
        for y in ev:
            if y not in tset or not g2[y]:
                continue
            a = M.series(y, 'a')
            s_ = sim[y]
            num = 0.0
            for i, t in enumerate(rng):
                e = s_[t] - a[t]
                if e == e:
                    num += e * gap[y][i]
            sh = num / g2[y]
            if abs(sh) >= 1e-4:
                share[y][sid] = sh
        if (k + 1) % 50 == 0:
            log('  importance: %d / %d shocks (%.0fs)' % (k + 1, len(shocks), time.time() - t0))
    # weights
    conc = Counter(M.stem(y) for y in targets)
    keyset = set(keys or ())
    res = {}
    for sid, kind, sname in shocks:
        sh = {y: d[sid] for y, d in share.items() if sid in d}
        ys = [y for y in targets]
        eq_w = sum(sh.get(y, 0.0) for y in ys) / max(1, len(ys))
        cw = sum(sh.get(y, 0.0) / conc[M.stem(y)] for y in ys) / max(1, len(conc))
        kw = (sum(sh.get(y, 0.0) for y in keyset if y in tset) / max(1, len(keyset & tset))) if keyset else None
        res[sid] = {'id': sid, 'kind': kind, 'series': sname, 'type': 'set by modeller' if sname in M.exog else
                    ('add-factor' if kind == 'addfactor' else 'exogenous'),
                    'desc': M.desc.get(sname, ''), 'reach': len(M.descendants(sname)) + (1 if kind == 'addfactor' else 0),
                    'w_all': eq_w, 'w_concept': cw, 'w_key': kw,
                    'n10': sum(1 for v in sh.values() if abs(v) >= 0.10),
                    'n50': sum(1 for v in sh.values() if abs(v) >= 0.50),
                    'top': sorted(sh.items(), key=lambda kv: -abs(kv[1]))[:25]}
    log('  importance of %d shocks over %d variables in %.1fs' % (len(shocks), len(targets), time.time() - t0))
    return res, share, targets


def _reach_of(M, n):
    c = M.__dict__.setdefault('_reach_cache', {})
    if n not in c:
        c[n] = M.reach_counts().get(n, 0) if n in M.reach_counts() else len(M.descendants(n))
    return c[n]


def aggregate_importance(M, share, targets, keys=None):
    """Importance of each shock averaged over the given variables only (e.g. one geography)."""
    tset = set(targets)
    conc = Counter(M.stem(y) for y in targets)
    keyset = set(keys or ()) & tset
    by = defaultdict(dict)
    for y in targets:
        for sid, v in share.get(y, {}).items():
            by[sid][y] = v
    res = {}
    for sid, sh in by.items():
        sname = sid[3:] if sid.startswith('AF:') else sid
        kind = 'addfactor' if sid.startswith('AF:') else 'data'
        res[sid] = {'id': sid, 'kind': kind, 'series': sname,
                    'type': 'set by modeller' if sname in M.exog else (
                        ('equation changed' if sname in M.eq_status else 'add-factor') if kind == 'addfactor' else
                        ('exogenous' if sname not in M.eqs else 'not evaluable')),
                    'desc': M.desc.get(sname, ''), 'reach': _reach_of(M, sname) + (1 if kind == 'addfactor' else 0),
                    'w_all': sum(sh.values()) / max(1, len(targets)),
                    'w_concept': sum(v / conc[M.stem(y)] for y, v in sh.items()) / max(1, len(conc)),
                    'w_key': (sum(sh.get(y, 0.0) for y in keyset) / len(keyset)) if keyset else None,
                    'n10': sum(1 for v in sh.values() if abs(v) >= 0.10),
                    'n50': sum(1 for v in sh.values() if abs(v) >= 0.50),
                    'top': sorted(sh.items(), key=lambda kv: -abs(kv[1]))[:25]}
    return res


def compute_importance_fast(M, keys=None, log=lambda m: None, prune=5e-4, keep=300):
    """Fast importance: trace every shock through the model using each equation's own split of its gap.

    For each variable y with an equation, its gap over the window is split into its inputs k and its
    add-factor (the same split as 'Where the gap comes from'):  w_k(y) = sum_t C_k,t g_t / sum_t g_t^2.
    Then the share of y's gap from a root shock s is
        S(y, s) = sum_k w_k(y) * S(k, s)   (+ w_AF(y) if s is y's own add-factor),
    with S(s, s) = 1 for an exogenous variable s. Loops in the model (GDP -> income -> consumption -> GDP)
    are solved by iterating. One pass over the model instead of one simulation per shock. It is exact for
    a linear model and close otherwise; 'importance --method exact' re-solves the model per shock."""
    t0 = time.time()
    rng = range(M.ws, M.we + 1)
    targets = [n for n in M.differs if n in M.eqs and M.eqs[n].evaluable]
    w, waf, preds = {}, {}, {}
    for k, y in enumerate(targets):
        d = M.dyn(y, periods=True)
        if not d or 'error' in d:
            continue
        g = [v if v == v else 0.0 for v in d['gap']]
        g2 = sum(v * v for v in g)
        if not g2:
            continue
        w[y] = {i: sum((c if c == c else 0.0) * gg for c, gg in zip(cs, g)) / g2 for i, cs in d['contrib'].items()}
        if d.get('af'):
            waf[y] = sum((c if c == c else 0.0) * gg for c, gg in zip(d['af'], g)) / g2
        preds[y] = list(w[y])
        if k and k % 5000 == 0:
            log('  importance (fast): equation splits %d / %d' % (k, len(targets)))
    S = {}
    roots = set()

    def src(k):
        if k in S:
            return S[k]
        if k in w:          # endogenous, filled in its own turn
            return {}
        roots.add(k)        # exogenous / set by modeller / not evaluable: a root shock
        S[k] = {k: 1.0}
        return S[k]

    def combine(y):
        acc = defaultdict(float)
        for k, wk in w[y].items():
            if abs(wk) < 1e-9:
                continue
            for sid, v in src(k).items():
                acc[sid] += wk * v
        if y in waf and abs(waf[y]) > 1e-9:
            acc['AF:' + y] += waf[y]
        out = {a: b for a, b in acc.items() if abs(b) >= prune}
        if len(out) > keep:
            out = dict(sorted(out.items(), key=lambda kv: -abs(kv[1]))[:keep])
        return out
    comps = _scc_order(list(w), preds)
    for c in comps:
        if len(c) == 1 and c[0] not in preds.get(c[0], ()):
            S[c[0]] = combine(c[0])
            continue
        for y in c:
            S[y] = {}
        for it in range(200):
            mx = 0.0
            for y in c:
                new = combine(y)
                old = S[y]
                for kk in set(new) | set(old):
                    mx = max(mx, abs(new.get(kk, 0.0) - old.get(kk, 0.0)))
                S[y] = new
            if mx < 1e-6:
                break
    share = {y: S[y] for y in w}
    res = aggregate_importance(M, share, targets, keys)
    log('  importance (fast): %d shocks traced through %d equations in %.1fs' % (len(res), len(w), time.time() - t0))
    return res, share, targets
