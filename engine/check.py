"""Checking the equations against the data: does each formula give back what the scenario files say?

For every equation and every period of the window, the formula is computed from the data (its inputs and its
own lags as in the file, no add-factor) and compared with the variable's value in the file, in scenario A and
in scenario B. An equation is
  ok          it gives back the data (within the tolerance)
  mismatch    it does not: the difference is either the equation's add-factor (models like Moody's), or the
              equation is wrong or out of date (models without add-factors, like the loan model)
  cannot      it cannot be computed: a function nobody defined, coefficients C(i) not filled in, missing data
Standard library only.
"""
import math

from engine.formulas import EvalError, unknown_functions

NAN = float('nan')


def _scale(vals):
    v = [abs(x) for x in vals if x == x]
    return (sum(v) / len(v)) if v else 1.0


def test_one(M, n, eq, which, tol):
    """One equation in one scenario. Returns dict(status, worst, at, fit, data, why, unknown)."""
    out = {'status': 'ok', 'worst': 0.0, 'at': None, 'why': '', 'unknown': []}
    if eq is None:
        return dict(out, status='cannot', why='no equation')
    unk = unknown_functions(eq.rhs) + [f for f in unknown_functions(eq.lhs) if f not in unknown_functions(eq.rhs)]
    if unk:
        return dict(out, status='cannot', unknown=unk,
                    why='uses %s I do not know: %s' % ('a function' if len(unk) == 1 else 'functions',
                                                       ', '.join(unk)))
    if not eq.evaluable:
        return dict(out, status='cannot', why=eq.why or 'cannot be computed')
    data = M.series(n, which)
    if data is None:
        return dict(out, status='cannot', why='%s is not in scenario %s' % (n, which.upper()))
    get = M._getter(which)
    arr = list(data)
    win = [data[t] for t in range(M.ws, M.we + 1)]
    sc = _scale(win)
    fit, worst, at, got = [], 0.0, None, 0
    for t in range(M.ws, M.we + 1):
        y = data[t]
        try:
            yh = M._solve(n, get, arr, t, 0.0, eq)
        except EvalError as e:
            return dict(out, status='cannot', why=str(e))
        except (ZeroDivisionError, OverflowError, ValueError):
            yh = NAN
        arr[t] = data[t]
        fit.append(yh)
        if y != y or yh != yh:
            continue
        got += 1
        d = abs(yh - y) / max(abs(y), 0.1 * sc, 1e-12)
        if d > worst:
            worst, at = d, t
    out.update(fit=fit, data=win, worst=worst, at=M.labels[at] if at is not None else None)
    if not got:
        return dict(out, status='cannot', why='gives no value in the window (missing inputs or lags?)')
    out['status'] = 'ok' if worst <= tol else 'mismatch'
    return out


def check_model(M, tol=1e-4, protect=True):
    """Every equation, in A and in B. Returns {'rows': [...], 'unknown': {function: [variables]}}.
    protect: an equation that cannot be computed is marked not evaluable, so the solver leaves it alone."""
    rows, unknown = [], {}
    for n in sorted(set(M.eqs) | set(M.exog)):
        if n in M.exog:
            rows.append({'n': n, 'status': 'exogenous', 'text': M.exog[n].text, 'worst': None, 'at': None,
                         'why': '', 'unknown': []})
            continue
        eqa = M.eqs[n]
        ra = test_one(M, n, eqa, 'a', tol)
        rb = test_one(M, n, M.eqs_b.get(n, eqa), 'b', tol) if ra['status'] != 'cannot' else ra
        order = {'cannot': 2, 'mismatch': 1, 'ok': 0}
        r = ra if order[ra['status']] >= order[rb['status']] and (ra['status'] != rb['status'] or
                                                                   (ra['worst'] or 0) >= (rb['worst'] or 0)) else rb
        row = {'n': n, 'status': r['status'], 'text': eqa.text, 'worst': r['worst'], 'at': r['at'],
               'which': 'A' if r is ra else 'B', 'why': r['why'], 'unknown': r['unknown'],
               'worst_a': ra.get('worst'), 'worst_b': rb.get('worst')}
        rows.append(row)
        for f in r['unknown']:
            unknown.setdefault(f, []).append(n)
        if protect and r['status'] == 'cannot' and eqa.evaluable:
            eqa.evaluable = False
            eqa.why = r['why']
    if protect:
        M._dd.clear()
        M._resid.clear()
    return {'rows': rows, 'unknown': unknown, 'tol': tol}


def fit_rows(M, n, eq, tol):
    """The formula next to the data, period by period, in A and B (for showing one equation)."""
    ra = test_one(M, n, eq, 'a', tol)
    rb = test_one(M, n, M.eqs_b.get(n, eq) if eq is M.eqs.get(n) else eq, 'b', tol)
    return {'periods': M.labels[M.ws:M.we + 1], 'a': ra, 'b': rb,
            'status': max((ra['status'], rb['status']), key=lambda s: {'ok': 0, 'mismatch': 1, 'cannot': 2}[s])}


def _isfinite(v):
    return v == v and not math.isinf(v)
