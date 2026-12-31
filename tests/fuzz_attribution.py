"""Attribution fuzz test: python tests/fuzz_attribution.py [N] [seed]

Random small models (linear, products, ratios, logs, growth rates with lags, same-period loops, max/min),
random scenarios A and B (some with their own equations), holes in the data, random drivers and results,
both ways of splitting, hold on and off. On every run:
  - no crash, no infinite number
  - fair split (Shapley): the drivers plus "others" add up to B - A, and their shares to 100%
  - each driver alone: drivers + interaction + others add up to B - A
  - a linear model: both splits give the same numbers
  - a driver that does not feed a result gets 0
"""
import io
import math
import os
import random
import shutil
import sys
import tempfile
import traceback
import argparse

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from engine.build import build_model  # noqa: E402
from impact.explain import explain  # noqa: E402

P = ['%dQ%d' % (2024 + i // 4, i % 4 + 1) for i in range(16)]
F0 = 8                                       # A and B differ from here


def rand_model(rng, linear):
    """Exogenous X1..Xk and endogenous Y1..Ym, each Y from earlier variables (and maybe a loop)."""
    k = rng.randint(2, 9)
    m = rng.randint(2, 6)
    X = ['X%d' % i for i in range(1, k + 1)]
    Y = ['Y%d' % i for i in range(1, m + 1)]
    eqs = {}
    for j, y in enumerate(Y):
        pool = X + Y[:j]
        ins = rng.sample(pool, k=min(len(pool), rng.randint(1, 3)))
        terms = ['%.2f*%s' % (rng.uniform(-2, 2), v) for v in ins]
        if linear:
            form = rng.choice(['lvl', 'lvl', 'd'])
        else:
            form = rng.choice(['lvl', 'prod', 'ratio', 'log', 'dlog', 'max', 'd'])
        if form == 'lvl':
            eqs[y] = '%s = %.2f + %s' % (y, rng.uniform(-5, 5), ' + '.join(terms))
        elif form == 'd':
            eqs[y] = 'D(%s) = %.3f + %s' % (y, rng.uniform(-0.1, 0.1), ' + '.join('%.2f*D(%s)' % (rng.uniform(-1, 1), v) for v in ins))
        elif form == 'prod':
            eqs[y] = '%s = %s' % (y, ' * '.join(ins) if len(ins) > 1 else '%s * %s' % (ins[0], ins[0]))
        elif form == 'ratio':
            eqs[y] = '%s = %s / (1 + ABS(%s))' % (y, ins[0], ins[-1])
        elif form == 'log':
            eqs[y] = '%s = 10 + %s' % (y, ' + '.join('%.2f*LOG(ABS(%s) + 1)' % (rng.uniform(0.2, 3), v) for v in ins))
        elif form == 'dlog':
            eqs[y] = 'DLOG(%s) = 0.01 + %s' % (y, ' + '.join('%.2f*DLOG(ABS(%s) + 1)' % (rng.uniform(-0.5, 0.5), v) for v in ins))
        elif form == 'max':
            eqs[y] = '%s = @MAX(%s, %s)' % (y, ins[0], ins[-1] if len(ins) > 1 else '0')
    if m >= 3 and rng.random() < 0.3 and not linear:      # a same-period loop: Y1 also depends on the last Y
        y1 = Y[0]
        eqs[y1] = eqs[y1] + ' + 0.2*%s' % Y[-1]
    return X, Y, eqs


def solve(X, Y, eqs, data):
    """Compute the Y's period by period with the engine itself (so the data fit the equations)."""
    tmp = tempfile.mkdtemp()
    try:
        names = X + Y
        p = os.path.join(tmp, 'd.csv')
        with open(p, 'w') as f:
            f.write('date,' + ','.join(names) + '\n')
            for t, lab in enumerate(P):
                f.write(lab + ',' + ','.join(repr(data[n][t]) for n in names) + '\n')
        e = os.path.join(tmp, 'e.txt')
        open(e, 'w').write('\n'.join(eqs[y] for y in Y))
        ns = argparse.Namespace(a=[p], b=[p], eq=[e], eq_a=None, eq_b=None, name_a=None, name_b=None, sheet=None,
                                meta=None, start=P[1], end=P[-1], exog=None, af_suffix='_A', geo_sep='auto', tol=1e-6,
                                quiet=True, target=None, target_exog=False, area=None, adj_threshold=0.25,
                                map_geo=False, map_boxes=40)
        old, sys.stderr = sys.stderr, io.StringIO()
        try:
            M, _, _ = build_model(ns)
            nodes = [y for y in Y if y in M.eqs and M.eqs[y].evaluable]
            for y in nodes:                       # no add-factor: the data are what the equations give
                M._resid[(y, 'a')] = ([0.0] * (M.we - M.ws + 1), [0.0] * (M.we - M.ws + 1))
            sim = M.simulate(nodes)
        finally:
            sys.stderr = old
        for y in Y:
            if y in sim:
                data[y] = [data[y][t] if t < M.ws else sim[y][t] for t in range(len(P))]
        return data
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def one_case(rng, linear):
    X, Y, eqs_a = rand_model(rng, linear)
    eqs_b = dict(eqs_a)
    if rng.random() < 0.3:                       # B changes one equation
        y = rng.choice(Y)
        eqs_b[y] = eqs_a[y].replace('+', '+ 0.5 +', 1) if '+' in eqs_a[y] else eqs_a[y] + ' + 0.5'
    base = {x: [rng.uniform(2, 20) * (1 + 0.01 * t) for t in range(len(P))] for x in X}
    base.update({y: [1.0 + t * 0.1 for t in range(len(P))] for y in Y})
    da = solve(X, Y, eqs_a, {k: list(v) for k, v in base.items()})
    db0 = {k: list(v) for k, v in base.items()}
    for x in rng.sample(X, k=rng.randint(1, len(X))):
        shock = rng.uniform(-0.3, 0.3) if not linear else rng.uniform(-3, 3)
        for t in range(F0, len(P)):
            db0[x][t] = base[x][t] * (1 + shock) if not linear else base[x][t] + shock
    db = solve(X, Y, eqs_b, db0)
    tmp = tempfile.mkdtemp()
    try:
        for nm, d in (('a.csv', da), ('b.csv', db)):
            with open(os.path.join(tmp, nm), 'w') as f:
                names = X + Y
                f.write('date,' + ','.join(names) + '\n')
                for t, lab in enumerate(P):
                    row = []
                    for n in names:
                        v = d[n][t]
                        if nm == 'b.csv' and n in X and t >= F0 and rng.random() < 0.03:
                            v = float('nan')              # a hole in a driver's B data
                        row.append('' if v != v else repr(v))
                    f.write(lab + ',' + ','.join(row) + '\n')
        open(os.path.join(tmp, 'ea.txt'), 'w').write('\n'.join(eqs_a.values()))
        open(os.path.join(tmp, 'eb.txt'), 'w').write('\n'.join(eqs_b.values()))
        split = eqs_a != eqs_b
        ns = argparse.Namespace(a=[os.path.join(tmp, 'a.csv')], b=[os.path.join(tmp, 'b.csv')],
                                eq=None if split else [os.path.join(tmp, 'ea.txt')],
                                eq_a=[os.path.join(tmp, 'ea.txt')] if split else None,
                                eq_b=[os.path.join(tmp, 'eb.txt')] if split else None,
                                name_a=None, name_b=None, sheet=None, meta=None, start=None, end=None, exog=None,
                                af_suffix='_A', geo_sep='auto', tol=1e-6, quiet=True, target=None, target_exog=False,
                                area=None, adj_threshold=0.25, map_geo=False, map_boxes=40)
        old, sys.stderr = sys.stderr, io.StringIO()
        try:
            M, _, _ = build_model(ns)
        finally:
            sys.stderr = old
        drivers = rng.sample(X, k=rng.randint(1, len(X)))
        if split:
            drivers += ['EQ:' + y for y in Y if eqs_a[y] != eqs_b[y]]
        if rng.random() < 0.3:
            drivers.append(rng.choice(Y))                        # an intermediate variable as a driver
        results = rng.sample(Y, k=rng.randint(1, len(Y)))
        hold = rng.random() < 0.7
        out = {}
        for method in ('shapley', 'one'):
            out[method] = explain(M, drivers, results, hold, method=method)
        if os.environ.get('CASE') and False:
            for method, r in out.items():
                for res in r.get('results', []):
                    print(method, res['name'], 'gap', res['gap'][-4:], '\n   c', [None if c is None else c[-4:] for c in res['c']],
                          '\n   others', res['others'][-4:], 'inter', res['inter'][-4:],
                          '\n   share', [None if c is None else c[-4:] for c in res['share']['c']], res['share']['others'][-4:], res['share']['inter'][-4:])
        return check(out, linear and hold, M, drivers, results), (X, Y, eqs_a, eqs_b, drivers, results, hold)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def check(out, linear, M, drivers, results):
    bad = []
    for method, r in out.items():
        if r.get('error'):
            bad.append('%s: %s' % (method, r['error']))
            continue
        for res in r['results']:
            T = len(res['gap'])
            for t in range(T):
                g = res['gap'][t]
                parts = [c[t] for c in res['c'] if c is not None]
                vals = parts + [res['others'][t], res['inter'][t]]
                if g is None:
                    continue
                if any(v is None for v in vals):
                    bad.append('%s %s %s: a part is missing while B - A is %g' % (method, res['name'], r['periods'][t], g))
                    continue
                if any(abs(v) == math.inf for v in vals):
                    bad.append('%s %s %s: infinite part' % (method, res['name'], r['periods'][t]))
                    continue
                tot = sum(parts) + res['others'][t] + res['inter'][t]
                scale = abs(g) + sum(abs(v) for v in vals)
                if abs(tot - g) > 1e-5 * scale + 1e-9:
                    bad.append('%s %s %s: parts add to %g, gap %g' % (method, res['name'], r['periods'][t], tot, g))
                if method == 'shapley' and not r['sampled'] and abs(res['inter'][t]) > 1e-5 * scale + 1e-9:
                    bad.append('shapley %s %s: interaction %g' % (res['name'], r['periods'][t], res['inter'][t]))
                sh = res['share']
                if sh['others'][t] is not None:
                    sv = [c[t] for c in sh['c'] if c is not None and c[t] is not None] + [sh['others'][t], sh['inter'][t] or 0]
                    s_ = sum(sv)
                    if abs(s_ - 1) > 1e-5 * (1 + sum(abs(v) for v in sv)):
                        bad.append('%s %s %s: shares add to %.4f' % (method, res['name'], r['periods'][t], s_))
            for d, c in zip(r['drivers'], res['c']):
                if c is not None and res['name'] not in d['up'] and any(abs(v) > 1e-9 for v in c if v is not None):
                    bad.append('%s: %s does not feed %s but got %s' % (method, d['label'], res['name'], c[-1]))
    vb = {d for d in drivers if ':' not in d}
    overlap = any(d.split(':', 1)[1] in vb for d in drivers if ':' in d)   # expected to share, not add
    if linear and not overlap and not out['shapley'].get('error') and not out['one'].get('error') and not out['shapley']['sampled']:
        for a, b in zip(out['shapley']['results'], out['one']['results']):
            for ca, cb in zip(a['c'], b['c']):
                if ca is None:
                    continue
                for t, (x, y) in enumerate(zip(ca, cb)):
                    if x is not None and y is not None and abs(x - y) > 1e-5 * (1 + abs(x)):
                        bad.append('linear model: Shapley %g vs alone %g for %s in %s'
                                   % (x, y, a['name'], out['shapley']['periods'][t]))
                        break
                    break
    return bad


def main():
    N = int(sys.argv[1]) if len(sys.argv) > 1 else 150
    seed = int(sys.argv[2]) if len(sys.argv) > 2 else 1
    rng = random.Random(seed)
    fails = crashes = 0
    only = int(os.environ['CASE']) if os.environ.get('CASE') else None
    for i in range(N):
        linear = rng.random() < 0.35
        sub = random.Random(rng.random())
        if only is not None and i != only:
            continue
        try:
            bad, case = one_case(sub, linear)
        except Exception as e:
            crashes += 1
            print('%3d CRASH %s: %s\n%s' % (i, type(e).__name__, e, ''.join(traceback.format_exc().splitlines(True)[-4:])))
            continue
        if bad:
            fails += 1
            print('%3d FAIL (%s) %s\n    drivers %s results %s hold %s\n    %s' % (
                i, 'linear' if linear else 'nonlinear', '; '.join(bad[:3]), case[4], case[5], case[6],
                ' | '.join(case[2].values())[:300]))
    print('%d random models: %d with a failed property, %d crashes' % (N, fails, crashes))
    return 1 if fails or crashes else 0


if __name__ == '__main__':
    sys.exit(main())
