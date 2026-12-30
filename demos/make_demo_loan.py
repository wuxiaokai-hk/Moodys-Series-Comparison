"""A small loan model for testing the equation check (python demos/make_demo_loan.py).

Macro drivers (GDP, house prices, disposable income, business investment, rates) in two scenarios, and the
loan/deposit system computed from them by known equations. equations.txt has the same equations, with two
things for the check to find:
  - DEPOSITS: the file says 0.30 on mortgage growth, the data was made with 0.45 (a wrong equation)
  - COMMERCIAL uses YOY(...), a function the engine does not know: define it as YOY(X) = X / X(-4) - 1
"""
import math
import os
import random

HERE = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'loan')
os.makedirs(HERE, exist_ok=True)
rng = random.Random(7)
P = ['%dQ%d' % (2010 + i // 4, i % 4 + 1) for i in range(76)]      # 2010Q1 - 2028Q4
F0 = P.index('2026Q1')


def macro(adverse):
    s = {k: [] for k in ('GDP', 'HPI', 'YD', 'BINV', 'GOC5Y', 'BOC', 'PRIME')}
    g, h, y, b = 500.0, 100.0, 300.0, 80.0
    r5, boc = 2.0, 1.0
    for i in range(len(P)):
        f = i >= F0
        shock = (i - F0 + 1) if f and adverse else 0
        gg = 0.005 + (0.002 * math.sin(i / 3) if not f else 0.004) - (0.006 * math.exp(-shock / 4) if shock else 0)
        g *= math.exp(gg)
        h *= math.exp(0.01 + (0.01 * math.cos(i / 5) if not f else 0.006) - (0.03 * math.exp(-shock / 3) if shock else 0))
        y *= math.exp(0.004 + 0.6 * (gg - 0.005))
        b *= math.exp(0.006 + 1.8 * (gg - 0.005))
        boc = (1.0 + 0.5 * math.sin(i / 7)) if not f else (2.75 + (1.0 if adverse else 0.0) * math.exp(-shock / 6))
        r5 = boc + 0.9 + (0.4 if adverse and f else 0.0)
        for k, v in zip(('GDP', 'HPI', 'YD', 'BINV', 'GOC5Y', 'BOC', 'PRIME'), (g, h, y, b, r5, boc, boc + 2.2)):
            s[k].append(v)
    return s


def system(s, hist=None):
    """The loan/deposit system. hist: the history to keep (noise in history, none in the forecast)."""
    n = len(P)
    o = {k: [math.nan] * n for k in ('MORTGAGE_RATE', 'DEPOSIT_RATE', 'MORTGAGE', 'COMMERCIAL', 'DEPOSITS',
                                     'TOTAL_LOANS', 'LTD')}
    for i in range(n):
        if hist is not None and i < F0:
            for k in o:
                o[k][i] = hist[k][i]
            continue
        e = (lambda sd: rng.gauss(0, sd)) if i < F0 else (lambda sd: 0.0)
        if i < 5:
            o['MORTGAGE_RATE'][i], o['DEPOSIT_RATE'][i] = 3.0, 0.8
            o['MORTGAGE'][i], o['COMMERCIAL'][i], o['DEPOSITS'][i] = 200.0 + i, 100.0 + i, 280.0 + i
        else:
            lg = lambda k, j: math.log(s[k][j] / s[k][j - 1])
            mr = o['MORTGAGE_RATE']
            mr[i] = mr[i - 1] + 0.5 * ((1.4 + 0.9 * s['GOC5Y'][i]) - mr[i - 1]) + e(0.05)
            dr = o['DEPOSIT_RATE']
            dr[i] = max(0.05, dr[i - 1] + 0.4 * ((0.1 + 0.55 * s['BOC'][i - 1]) - dr[i - 1]) + e(0.03))
            m = o['MORTGAGE']
            gm = (0.003 + 0.30 * math.log(m[i - 1] / m[i - 2]) + 0.12 * lg('HPI', i - 1) + 0.25 * lg('YD', i - 1)
                  - 0.010 * (mr[i - 1] - mr[i - 2]) + e(0.002))
            m[i] = m[i - 1] * math.exp(gm)
            c = o['COMMERCIAL']
            yoy = s['BINV'][i - 1] / s['BINV'][i - 5] - 1
            gc = (0.002 + 0.25 * math.log(c[i - 1] / c[i - 2]) + 0.40 * lg('GDP', i) + 0.15 * yoy
                  - 0.003 * (s['PRIME'][i - 1] - s['PRIME'][i - 2]) + e(0.002))
            c[i] = c[i - 1] * math.exp(gc)
            d = o['DEPOSITS']
            gd = (0.0005 + 0.25 * math.log(d[i - 1] / d[i - 2]) + 0.30 * lg('YD', i - 1)
                  + 0.45 * math.log(m[i - 1] / m[i - 2]) + e(0.002))           # the file says 0.30
            d[i] = d[i - 1] * math.exp(gd)
        o['TOTAL_LOANS'][i] = o['MORTGAGE'][i] + o['COMMERCIAL'][i]
        o['LTD'][i] = o['TOTAL_LOANS'][i] / o['DEPOSITS'][i]
    return o


def write(name, s, o):
    cols = list(s) + list(o)
    with open(os.path.join(HERE, name), 'w') as f:
        f.write('date,' + ','.join(cols) + '\n')
        for i, p in enumerate(P):
            f.write(p + ',' + ','.join('%.10g' % (s[k][i] if k in s else o[k][i]) for k in cols) + '\n')


sa, sb = macro(False), macro(True)
oa = system(sa)
ob = system(sb, hist=oa)
write('base.csv', sa, oa)
write('adverse.csv', sb, ob)
with open(os.path.join(HERE, 'equations.txt'), 'w') as f:
    f.write("""' Loan / deposit system (quarterly). Rates in %, balances in $ millions.
MORTGAGE_RATE = MORTGAGE_RATE(-1) + 0.5 * ((1.4 + 0.9 * GOC5Y) - MORTGAGE_RATE(-1))
DEPOSIT_RATE = @MAX(0.05, DEPOSIT_RATE(-1) + 0.4 * ((0.1 + 0.55 * BOC(-1)) - DEPOSIT_RATE(-1)))
DLOG(MORTGAGE) = 0.003 + 0.30 * DLOG(MORTGAGE(-1)) + 0.12 * DLOG(HPI(-1)) + 0.25 * DLOG(YD(-1)) - 0.010 * D(MORTGAGE_RATE(-1))
DLOG(COMMERCIAL) = 0.002 + 0.25 * DLOG(COMMERCIAL(-1)) + 0.40 * DLOG(GDP) + 0.15 * YOY(BINV(-1)) - 0.003 * D(PRIME(-1))
DLOG(DEPOSITS) = 0.0005 + 0.25 * DLOG(DEPOSITS(-1)) + 0.30 * DLOG(YD(-1)) + 0.30 * DLOG(MORTGAGE(-1))
TOTAL_LOANS = MORTGAGE + COMMERCIAL
LTD = TOTAL_LOANS / DEPOSITS
""")
print('Written', HERE)
