"""Summary tab: the key variables and the sentences that explain them."""
import time
from collections import Counter, defaultdict, deque

from engine.files import NAN
from engine.formulas import EvalError
from engine.fmt import _r, fmt
from compare.importance import _pct_word


def pick_key_vars(M, user=None, n=8):
    """Key variables = the hubs that carry the scenario: changed variables with an equation that the
    largest number of other variables depend on (one per concept), plus any the user names."""
    out = []
    for u in user or ():
        u = u.upper()
        if u in M.a or u in M.b:
            out.append(u)
    reach = M.reach_counts()
    cands = [v for v in M.differs if v in M.eqs and M.eqs[v].evaluable and v not in M.af_series]
    cands.sort(key=lambda v: (-reach.get(v, 0), -M.stats[v]['score']))
    stems = {M.stem(v) for v in out}
    for v in cands:
        if len(out) >= n + len(user or ()):
            break
        if M.stem(v) in stems or v in out:
            continue
        stems.add(M.stem(v))
        out.append(v)
    return out


def build_summary(M, args, log=lambda m: None):
    t0 = time.time()
    rng = list(range(M.ws, M.we + 1))
    per = [M.labels[t] for t in rng]
    keys = pick_key_vars(M, getattr(args, 'key_list', None), getattr(args, 'summary_n', 8))

    def sid(kind, sname):
        return sname if kind == 'data' else 'AF:' + sname

    # 1. attribution of each key variable's gap to the scenario shocks, every quarter
    attr = {}
    for y in keys:
        if y not in M.eqs or not M.eqs[y].evaluable:
            continue
        try:
            res, joint, gap = M.attribute(y)
        except (EvalError, ValueError, ZeroDivisionError, OverflowError):
            continue
        attr[y] = {'gap': [_r(v) for v in gap],
                   'rows': [[sid(k, sn), [_r(v, 5) for v in e]] for k, sn, e in res
                            if max([abs(v) for v in e if v == v] + [0]) > 1e-6 * max([abs(g) for g in gap if g == g] + [1e-30])]}
    log('  summary: attribution of %d key variables in %.1fs' % (len(attr), time.time() - t0))

    # 2. scenario shocks, ranked by how much of the key variables they explain
    weight = defaultdict(float)
    for y, a in attr.items():   # share of the key variable's movement over the whole window
        den = sum(abs(v) for v in a['gap'] if v is not None)
        for sname, e in a['rows']:
            if den:
                weight[sname] += min(1.5, sum(abs(v) for v in e if v is not None) / den)
    shocks = []
    for n in M.shock_list():
        k = M.kind(n)
        t = M.af_target(n) if k == 'F' else None
        if t is None and k in ('A', 'Q'):
            t = n
        node = 'AF:' + t if t else n
        st = M.stats[n]
        shocks.append({'id': node, 'series': n, 'target': t, 'kind': k, 'desc': M.desc.get(t or n, ''),
                       'first': M.labels[st['first']] if st['first'] is not None else '',
                       'dmax': _r(st['dmax']), 'pmax': _r(st['pmax'], 4), 'tmax': M.labels[st['tmax']],
                       'pend': _r(st['pend'], 4), 'dend': _r(st['dend']), 'w': round(weight.get(node, 0.0), 4)})
    known = {x['id'] for x in shocks}
    for sname in weight:  # sources that appear in attribution but not in the shock list (e.g. not-evaluable data)
        if sname not in known:
            base = sname[3:] if sname.startswith('AF:') else sname
            st = M.stats.get(base)
            shocks.append({'id': sname, 'series': base, 'target': base if sname.startswith('AF:') else None,
                           'kind': M.kind(base), 'desc': M.desc.get(base, ''),
                           'first': M.labels[st['first']] if st and st['first'] is not None else '',
                           'dmax': _r(st['dmax']) if st else None, 'pmax': _r(st['pmax'], 4) if st else None,
                           'tmax': M.labels[st['tmax']] if st else '', 'pend': _r(st['pend'], 4) if st else None,
                           'dend': _r(st['dend']) if st else None, 'w': round(weight[sname], 4)})
    shocks.sort(key=lambda x: (-x['w'], x['first']))

    # 3. transmission map: shocks + key variables, linked through the equations
    mshocks = [x for x in shocks if x['w'] >= 0.02][:10] or shocks[:6]
    nodes = [x['id'] for x in mshocks] + [k for k in keys if k not in [x['id'] for x in mshocks]]
    inset = set(k for k in keys)
    edges = {}

    def per_share(child, parent):
        d = M.dyn(child, periods=True)
        if not d or 'error' in d or parent not in d.get('contrib', {}):
            return None
        return [(c / g) if (g == g and c == c and abs(g) > 1e-12 * max(1.0, abs(M.series(child, 'a')[t])))
                else None for c, g, t in zip(d['contrib'][parent], d['gap'], rng)]

    def af_share(child):
        d = M.dyn(child, periods=True)
        if not d or 'error' in d or not d.get('af'):
            return None
        return [(c / g) if (g == g and c == c and abs(g) > 1e-12) else None for c, g in zip(d['af'], d['gap'])]

    def chain(path):
        out = None
        for a, b in zip(path, path[1:]):
            sh = per_share(b, a)
            if sh is None:
                return None
            out = sh if out is None else [(x * y) if (x is not None and y is not None) else None for x, y in zip(out, sh)]
        return out

    for src in nodes:
        if src.startswith('AF:'):
            tgt = src[3:]
            if tgt in inset:
                edges[(src, tgt)] = (1, af_share(tgt))
            start = tgt
            if tgt not in inset:   # add-factor on a non-key variable: continue from it
                pass
            else:
                continue
        else:
            start = src
        # BFS from start, stopping at key variables
        prev, q, seen = {start: None}, deque([start]), {start}
        while q:
            u = q.popleft()
            for v in M.children.get(u, ()):
                if v in seen or v not in M.differs_any:
                    continue
                seen.add(v)
                prev[v] = u
                if v in inset and v != src:
                    path = [v]
                    while path[-1] != start:
                        path.append(prev[path[-1]])
                    path = path[::-1]
                    if src.startswith('AF:'):
                        sh = chain(path)
                        a0 = af_share(start)
                        sh = [(x * y) if (x is not None and y is not None) else None for x, y in zip(a0, sh)] \
                            if (sh is not None and a0 is not None) else None
                    else:
                        sh = chain(path)
                    edges[(src, v)] = (len(path) - 1 + (1 if src.startswith('AF:') else 0), sh)
                    continue
                q.append(v)
    nodemeta = {}
    for nid in nodes:
        base = nid[3:] if nid.startswith('AF:') else nid
        a, b = M.series(base, 'a'), M.series(base, 'b')
        gp = []
        for t in rng:
            x, y = a[t] if a else NAN, b[t] if b else NAN
            gp.append(_r((y - x) / abs(x) * 100, 4) if (x == x and y == y and x) else None)
        nodemeta[nid] = {'label': ('add-factor of ' + base) if nid.startswith('AF:') else base,
                         'desc': M.desc.get(base, ''), 'shock': nid in [x['id'] for x in mshocks],
                         'pgap': gp, 'kind': M.kind(base)}
    mp = {'nodes': [dict(id=n, **nodemeta[n]) for n in nodes],
          'edges': [[a, b, steps, [_r(v, 3) for v in sh] if sh else None] for (a, b), (steps, sh) in edges.items()]}

    # 4. written summary
    cc = Counter(M.change_class(n) for n in M.differs)
    first = min((M.stats[n]['first'] for n in M.differs if M.stats[n]['first'] is not None), default=None)
    lines = []
    lines.append('B (%s) starts to differ from A (%s) in %s. %d series differ: %d were changed directly by the '
                 'scenario (exogenous variables, add-factors%s) and %d moved only because the model\'s equations passed '
                 'those changes on.' % (M.B.label, M.A.label, M.labels[first] if first is not None else '?',
                                        len(M.differs), cc.get('D', 0),
                                        ' or equation changes' if M.eq_status else '', cc.get('M', 0))
                 if M.has_eqs else
                 'B (%s) starts to differ from A (%s) in %s; %d series differ.' % (
                     M.B.label, M.A.label, M.labels[first] if first is not None else '?', len(M.differs)))
    sh_lines = []
    for x in shocks[:6]:
        nm = x['series'] if not x['id'].startswith('AF:') else M.af_label(x['target'])
        dsc = (' (%s)' % x['desc']) if x['desc'] else ''
        if x['id'].startswith('AF:') and x['series'] == x['target']:
            mag = ('its equation differs between A and B' if x['target'] in M.eq_status
                   else 'its equation\'s residual (add-factor) was changed')
        else:
            mag = 'largest change %s (%s) in %s, %s by %s' % (fmt(x['dmax']), _pct_word(x['pmax']), x['tmax'],
                                                           _pct_word(x['pend']), M.labels[M.we])
        sh_lines.append('%s%s: from %s; %s.' % (nm, dsc, x['first'], mag))
    key_lines = []
    lab = {x['id']: (x['series'] if not x['id'].startswith('AF:') else M.af_label(x['target'])) for x in shocks}
    for y in keys:
        st = M.stats.get(y)
        if not st:
            continue
        txt = '%s%s: %s vs A at %s (largest %s in %s).' % (
            y, (' (%s)' % M.desc[y]) if M.desc.get(y) else '', _pct_word(st['pend']), M.labels[st['tend']],
            _pct_word(st['pmax']), M.labels[st['tmax']])
        a = attr.get(y)
        if a:
            g = a['gap']
            i = max(j for j, v in enumerate(g) if v is not None)
            parts = sorted(((r[1][i] or 0) / g[i], r[0]) for r in a['rows'] if g[i]) if g[i] else []
            parts = sorted(parts, key=lambda z: -abs(z[0]))[:3]
            if parts:
                txt += ' Its gap comes from ' + ', '.join('%s %.0f%%' % (lab.get(sn, sn), 100 * v) for v, sn in parts) + '.'
        key_lines.append(txt)
    spread = []
    if M.has_eqs:
        sc = Counter(M.stem(n) for n in M.differs if M.change_class(n) == 'D' and M.kind(n) != 'F')
        if sc:
            spread.append('Directly changed concepts: ' + ', '.join('%s (%d)' % kv for kv in sc.most_common(6)) + '.')
    log('  summary built in %.1fs' % (time.time() - t0))
    return {'per': per, 'keys': keys, 'attr': attr, 'shocks': shocks[:30], 'map': mp,
            'text': {'intro': lines, 'shocks': sh_lines, 'keys': key_lines, 'spread': spread}}
