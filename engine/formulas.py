"""EViews-style formulas: tokenizer, parser, evaluator (with the EViews @functions), and the
compiler that turns a formula into a fast Python function."""
import math
import re

from engine.files import NAN, parse_period


# --------------------------------------------------------------------------
# EViews-style equations: tokenizer, parser, evaluator


# --------------------------------------------------------------------------


class ParseError(Exception):
    pass


class EvalError(Exception):
    pass


_TOKRE = re.compile(r'''\s*(?:
    (?P<str>"[^"]*")
  | (?P<num>(?:\d+\.\d*|\.\d+|\d+)(?:[eE][-+]?\d+)?)
  | (?P<name>@?[A-Za-z_][A-Za-z0-9_$.%#]*)
  | (?P<op>\*\*|<=|>=|<>|[-+*/^(),=<>])
)''', re.X)


FUNCS = {'LOG', 'LN', 'EXP', 'ABS', 'SQR', 'SQRT', 'D', 'DLOG', 'LOG10', 'INV', 'LAG'}


EXCLUDE = {'C', 'AR', 'MA', 'SAR', 'SMA', 'PDL', 'NA'}


def tokenize(s):
    toks, pos, n = [], 0, len(s)
    while pos < n:
        if s[pos].isspace():
            pos += 1
            continue
        m = _TOKRE.match(s, pos)
        if not m or m.end() == pos:
            raise ParseError('unexpected character %r at "%s"' % (s[pos], s[max(0, pos - 15):pos + 10]))
        if m.group('str') is not None:
            toks.append(('str', m.group('str')[1:-1]))
        elif m.group('num') is not None:
            toks.append(('num', m.group('num')))
        elif m.group('name') is not None:
            toks.append(('name', m.group('name')))
        else:
            op = m.group('op')
            toks.append(('op', '^' if op == '**' else op))
        pos = m.end()
    return toks


class _Parser:
    def __init__(self, toks):
        self.t = toks
        self.i = 0

    def peek(self, k=0):
        j = self.i + k
        return self.t[j] if j < len(self.t) else (None, None)

    def take(self):
        tok = self.peek()
        self.i += 1
        return tok

    def expect(self, v):
        if self.take()[1] != v:
            raise ParseError('expected %r' % v)

    def parse(self):
        n = self.full()
        if self.i != len(self.t):
            raise ParseError('unexpected %r' % (self.peek()[1],))
        return n

    def full(self):   # a or b
        n = self.andx()
        while self.peek()[0] == 'name' and self.peek()[1].upper() == 'OR':
            self.take()
            n = ('bin', 'OR', n, self.andx())
        return n

    def andx(self):   # a and b
        n = self.cmp()
        while self.peek()[0] == 'name' and self.peek()[1].upper() == 'AND':
            self.take()
            n = ('bin', 'AND', n, self.cmp())
        return n

    def cmp(self):    # a < b, a = b, ...
        n = self.expr()
        while self.peek()[1] in ('<', '>', '<=', '>=', '=', '<>') and self.peek()[0] == 'op':
            op = self.take()[1]
            n = ('bin', op, n, self.expr())
        return n

    def expr(self):
        n = self.term()
        while self.peek()[1] in ('+', '-'):
            op = self.take()[1]
            n = ('bin', op, n, self.term())
        return n

    def term(self):
        n = self.unary()
        while self.peek()[1] in ('*', '/'):
            op = self.take()[1]
            n = ('bin', op, n, self.unary())
        return n

    def unary(self):
        if self.peek()[1] in ('-', '+'):
            op = self.take()[1]
            u = self.unary()
            return ('neg', u) if op == '-' else u
        return self.power()

    def power(self):
        b = self.atom()
        if self.peek()[1] == '^':
            self.take()
            return ('bin', '^', b, self.unary())
        return b

    def _try_lag(self):
        # NAME ( [+-] int )
        t0, t1, t2, t3 = self.peek(0), self.peek(1), self.peek(2), self.peek(3)
        if t0[1] != '(':
            return None
        if t1[0] == 'num' and t2[1] == ')' and re.fullmatch(r'\d+', t1[1]):
            self.i += 3
            return int(t1[1])
        if t1[1] in ('-', '+') and t2[0] == 'num' and t3[1] == ')' and re.fullmatch(r'\d+', t2[1]):
            self.i += 4
            return -int(t2[1]) if t1[1] == '-' else int(t2[1])
        return None

    def atom(self):
        kind, val = self.take()
        if kind == 'num':
            return ('num', float(val))
        if kind == 'str':
            return ('str', val)
        if kind == 'op' and val == '(':
            n = self.full()
            self.expect(')')
            return n
        if kind == 'name':
            up = val.upper()
            is_func = up in FUNCS or up.startswith('@')
            if self.peek()[1] == '(':
                if not is_func:
                    lag = self._try_lag()
                    if lag is not None:
                        return ('coef', lag) if up == 'C' else ('var', up, lag)
                self.take()
                args = []
                if self.peek()[1] != ')':
                    args.append(self.full())
                    while self.peek()[1] == ',':
                        self.take()
                        args.append(self.full())
                self.expect(')')
                return ('call', up, args)
            if up.startswith('@'):
                return ('call', up, [])
            return ('var', up, 0)
        raise ParseError('unexpected %r' % (val,))


def parse_expr(toks):
    if not toks:
        raise ParseError('empty expression')
    p = _Parser(toks)
    try:
        return p.parse()
    except ParseError as e:
        near = ' '.join(v for _, v in toks[max(0, p.i - 4):p.i + 2])
        raise ParseError('%s, near "%s"' % (e, near))


def ast_vars(node, out=None):
    """Ordered unique variable names in an expression."""
    if out is None:
        out = []
    k = node[0]
    if k == 'var':
        if node[1] not in out and node[1] not in EXCLUDE:
            out.append(node[1])
    elif k == 'neg':
        ast_vars(node[1], out)
    elif k == 'bin':
        ast_vars(node[2], out)
        ast_vars(node[3], out)
    elif k == 'call':
        for a in node[2]:
            ast_vars(a, out)
    return out


def ast_has(node, kinds):
    k = node[0]
    if k in kinds:
        return True
    if k == 'neg':
        return ast_has(node[1], kinds)
    if k == 'bin':
        return ast_has(node[2], kinds) or ast_has(node[3], kinds)
    if k == 'call':
        return any(ast_has(a, kinds) for a in node[2])
    return False


def _const(node):
    if node[0] == 'num':
        return node[1]
    if node[0] == 'neg' and node[1][0] == 'num':
        return -node[1][1]
    raise EvalError('expected a constant argument')


def _log(v):
    return math.log(v) if v > 0 else NAN


def _exp(v):
    try:
        return math.exp(v)
    except OverflowError:
        return NAN


def _pow(x, y):
    if x != x or y != y:
        return NAN
    if x < 0 and not float(y).is_integer():
        return NAN
    try:
        return float(x ** y)
    except (OverflowError, ZeroDivisionError, ValueError):
        return NAN


def _diff(xs, k):
    return [xs[i] - xs[i - k] for i in range(k, len(xs))]


# ---- fast single-period evaluation: each formula is turned into a small Python function once


def _dv(p, q):
    return p / q if q != 0 else NAN


def _sq(v):
    return math.sqrt(v) if v >= 0 else NAN


def _pc(p, q):
    return p / q - 1 if q != 0 else NAN


_CMP = {'<': lambda a, b: a < b, '>': lambda a, b: a > b, '<=': lambda a, b: a <= b, '>=': lambda a, b: a >= b,
        '=': lambda a, b: a == b, '<>': lambda a, b: a != b, 'AND': lambda a, b: bool(a) and bool(b),
        'OR': lambda a, b: bool(a) or bool(b)}


def _cmp(op, p, q):
    return NAN if (p != p or q != q) else (1.0 if _CMP[op](p, q) else 0.0)


def compile_expr(node, ppy, bind=False):
    """Turn an expression into f(get, t) -> float, the same numbers as evaluate(node, get, t, t, ppy)[0].
    bind=True gives mk(get) -> f(t) instead, with the series looked up once.
    Parts it does not know are left to evaluate(). Returns None if the code cannot be built."""
    names, fbs = {}, []

    def v(name):
        if name not in names:
            names[name] = len(names)
        return names[name]

    def tt(k):
        return 't' if k == 0 else 't%+d' % k

    def g(n, o):
        k = n[0]
        if k == 'num':
            x = float(n[1])
            return repr(x) if x == x and abs(x) != float('inf') else 'float(%r)' % repr(x)
        if k == 'var':
            if n[1] == 'NA':
                return 'NAN'
            i, lag = v(n[1]), n[2] + o
            if lag == 0:
                return 'v%d[t]' % i
            if lag < 0:
                return '(v%d[%s] if t >= %d else NAN)' % (i, tt(lag), -lag)
            return '(v%d[%s] if %s < n%d else NAN)' % (i, tt(lag), tt(lag), i)
        if k == 'neg':
            return '(-%s)' % g(n[1], o)
        if k == 'bin':
            op = n[1]
            a, b = g(n[2], o), g(n[3], o)
            if op in ('+', '-', '*'):
                return '(%s %s %s)' % (a, op, b)
            if op == '/':
                return '_dv(%s, %s)' % (a, b)
            if op == '^':
                return '_pw(%s, %s)' % (a, b)
            if op in _CMP:
                return '_cmp(%r, %s, %s)' % (op, a, b)
        if k == 'call':
            f, args = n[1].lstrip('@'), n[2]
            try:
                if f in ('LOG', 'LN') and len(args) == 1:
                    return '_lg(%s)' % g(args[0], o)
                if f == 'EXP' and len(args) == 1:
                    return '_ex(%s)' % g(args[0], o)
                if f == 'ABS' and len(args) == 1:
                    return 'abs(%s)' % g(args[0], o)
                if f in ('SQR', 'SQRT') and len(args) == 1:
                    return '_sq(%s)' % g(args[0], o)
                if f in ('D', 'DLOG') and 1 <= len(args) <= 3:
                    order = int(_const(args[1])) if len(args) > 1 else 1
                    seas = int(_const(args[2])) if len(args) > 2 else 0
                    if order + seas <= 8:
                        base = (lambda q: '_lg(%s)' % g(args[0], q)) if f == 'DLOG' else (lambda q: g(args[0], q))
                        h = base
                        for _ in range(order):
                            h = (lambda hh: (lambda q: '(%s - %s)' % (hh(q), hh(q - 1))))(h)
                        if seas:
                            h = (lambda hh: (lambda q: '(%s - %s)' % (hh(q), hh(q - seas))))(h)
                        return h(o)
                if f in ('PCH', 'PC', 'PCHY', 'PCY', 'PCHA', 'PCA') and len(args) == 1:
                    lag = ppy if f in ('PCHY', 'PCY') else 1
                    e = '_pc(%s, %s)' % (g(args[0], o), g(args[0], o - lag))
                    if f in ('PCHA', 'PCA'):
                        e = '(_pw(1 + %s, %d) - 1)' % (e, ppy)
                    if f in ('PC', 'PCY', 'PCA'):
                        e = '(100 * %s)' % e
                    return e
                if f in ('MOVAV', 'MOVSUM') and len(args) == 2:
                    m = int(_const(args[1]))
                    if 1 <= m <= 40:
                        e = ' + '.join(g(args[0], o - j) for j in range(m - 1, -1, -1))
                        return '((%s) / %d)' % (e, m) if f == 'MOVAV' else '(%s)' % e
            except EvalError:
                pass
        fbs.append(n)                         # anything else: the general evaluator, for this one period
        return 'FB(%d, %s, G)' % (len(fbs) - 1, tt(o))

    try:
        body = g(node, 0)
        look = ''.join('    v%d = G(%r); n%d = len(v%d)\n' % (i, nm, i, i) for nm, i in names.items())
        if bind:
            src = 'def f(G):\n' + look + '    def g(t):\n        return %s\n    return g\n' % body
        else:
            src = 'def f(G, t):\n' + look + '    return %s\n' % body
        ns = {'NAN': NAN, '_lg': _log, '_ex': _exp, '_pw': _pow, '_dv': _dv, '_sq': _sq, '_pc': _pc,
              '_cmp': _cmp, 'FB': lambda j, i, G: evaluate(fbs[j], G, i, i, ppy)[0]}
        exec(compile(src, '<formula>', 'exec'), ns)
        return ns['f']
    except (SyntaxError, RecursionError, MemoryError, ValueError, OverflowError):
        return None


# periods of the loaded data, set by Model, used by date functions (@DURING, @ELEM, @SEAS, ...)


PERIODS = {'keys': [], 'index': {}}


def set_periods(keys):
    PERIODS['keys'] = list(keys)
    PERIODS['index'] = {k: i for i, k in enumerate(keys)}


def _period_idx(text, end=False):
    """'2020q1' -> index of that period; a year like '2020' -> its first (or last) period."""
    t = text.strip()
    p = parse_period(t)
    if p is None:
        raise EvalError('cannot read date %r' % text)
    key, idx, keys = p[0], PERIODS['index'], PERIODS['keys']
    if key in idx:
        return idx[key]
    # coarser date (a year) or a date outside the data: nearest period
    cands = [i for i, k in enumerate(keys) if k[0] == key[0]] if key[1] == 1 else []
    if cands:
        return cands[-1] if end else cands[0]
    if keys and key < keys[0]:
        return 0 if not end else -1
    return len(keys) if not end else len(keys) - 1


def _sample_mask(text, lo, hi):
    """EViews sample string '2020q1 2020q4 2022q1 2022q2' (pairs; '@first'/'@last' allowed)."""
    toks = text.replace(',', ' ').split()
    n = len(PERIODS['keys'])
    if len(toks) == 1:
        toks = toks * 2
    if len(toks) % 2:
        raise EvalError('odd number of dates in sample %r' % text)
    out = [0.0] * (hi - lo + 1)
    for a, b in zip(toks[::2], toks[1::2]):
        ia = 0 if a.lower() == '@first' else _period_idx(a)
        ib = n - 1 if b.lower() == '@last' else _period_idx(b, end=True)
        for t in range(max(lo, ia), min(hi, ib) + 1):
            out[t - lo] = 1.0
    return out


def _sarg(node, fn):
    if node[0] != 'str':
        raise EvalError('%s needs a date string argument' % fn)
    return node[1]


def _period_field(t, field):
    keys = PERIODS['keys']
    if not 0 <= t < len(keys):
        return NAN
    y, kind, sub = keys[t]
    if field == 'YEAR':
        return float(y)
    if kind == 2:
        q, m = sub, sub * 3
    elif kind == 3 or kind == 4:
        m = sub
        q = (m - 1) // 3 + 1
    elif kind == 5:
        m = sub // 100
        q = (m - 1) // 3 + 1
    else:
        q = m = NAN
    return float(q if field == 'QUARTER' else m)


def evaluate(node, get, lo, hi, ppy):
    """Evaluate an expression for period indices lo..hi; returns list of floats (NaN = missing)."""
    k = node[0]
    if k == 'str':
        raise EvalError('text %r used as a number' % node[1])
    if k == 'num':
        return [node[1]] * (hi - lo + 1)
    if k == 'var':
        if node[1] == 'NA':
            return [NAN] * (hi - lo + 1)
        s = get(node[1])
        a, b = lo + node[2], hi + node[2]
        n = len(s)
        if a >= 0 and b < n:
            return list(s[a:b + 1])
        return [s[t] if 0 <= t < n else NAN for t in range(a, b + 1)]
    if k == 'neg':
        return [-v for v in evaluate(node[1], get, lo, hi, ppy)]
    if k == 'bin':
        op = node[1]
        x = evaluate(node[2], get, lo, hi, ppy)
        y = evaluate(node[3], get, lo, hi, ppy)
        if op == '+':
            return [p + q for p, q in zip(x, y)]
        if op == '-':
            return [p - q for p, q in zip(x, y)]
        if op == '*':
            return [p * q for p, q in zip(x, y)]
        if op == '/':
            return [p / q if q != 0 else NAN for p, q in zip(x, y)]
        if op == '^':
            return [_pow(p, q) for p, q in zip(x, y)]
        if op in ('<', '>', '<=', '>=', '=', '<>', 'AND', 'OR'):
            f = {'<': lambda a, b: a < b, '>': lambda a, b: a > b, '<=': lambda a, b: a <= b,
                 '>=': lambda a, b: a >= b, '=': lambda a, b: a == b, '<>': lambda a, b: a != b,
                 'AND': lambda a, b: bool(a) and bool(b), 'OR': lambda a, b: bool(a) or bool(b)}[op]
            return [NAN if (p != p or q != q) else (1.0 if f(p, q) else 0.0) for p, q in zip(x, y)]
        raise EvalError('operator %s' % op)
    if k == 'coef':
        raise EvalError('equation has unsubstituted coefficient C(%d)' % node[1])
    if k == 'call':
        f = node[1].lstrip('@')
        args = node[2]
        if f in USER_PY:
            return _call_python(f, args, get, lo, hi, ppy)
        if f in ('LOG', 'LN'):
            return [_log(v) for v in evaluate(args[0], get, lo, hi, ppy)]
        if f == 'EXP':
            return [_exp(v) for v in evaluate(args[0], get, lo, hi, ppy)]
        if f == 'ABS':
            return [abs(v) for v in evaluate(args[0], get, lo, hi, ppy)]
        if f in ('SQR', 'SQRT'):
            return [math.sqrt(v) if v >= 0 else NAN for v in evaluate(args[0], get, lo, hi, ppy)]
        if f in ('D', 'DLOG'):
            order = int(_const(args[1])) if len(args) > 1 else 1
            seas = int(_const(args[2])) if len(args) > 2 else 0
            xs = evaluate(args[0], get, lo - order - seas, hi, ppy)
            if f == 'DLOG':
                xs = [_log(v) for v in xs]
            for _ in range(order):
                xs = _diff(xs, 1)
            if seas:
                xs = _diff(xs, seas)
            return xs
        if f in ('PCH', 'PC', 'PCHY', 'PCY', 'PCHA', 'PCA'):
            lag = ppy if f in ('PCHY', 'PCY') else 1
            xs = evaluate(args[0], get, lo - lag, hi, ppy)
            out = [xs[i] / xs[i - lag] - 1 if xs[i - lag] != 0 else NAN for i in range(lag, len(xs))]
            if f in ('PCHA', 'PCA'):
                out = [_pow(1 + v, ppy) - 1 for v in out]
            if f in ('PC', 'PCY', 'PCA'):
                out = [100 * v for v in out]
            return out
        if f in ('MOVAV', 'MOVSUM'):
            n = int(_const(args[1]))
            xs = evaluate(args[0], get, lo - n + 1, hi, ppy)
            out = [sum(xs[i - n + 1:i + 1]) for i in range(n - 1, len(xs))]
            return [v / n for v in out] if f == 'MOVAV' else out
        if f == 'TREND':
            base = _period_idx(_sarg(args[0], '@TREND')) if args else 0
            return [float(t - base) for t in range(lo, hi + 1)]
        if f in ('DURING', 'ISPERIOD'):
            return _sample_mask(_sarg(args[0], '@' + f), lo, hi)
        if f in ('BEFORE', 'AFTER'):
            i0 = _period_idx(_sarg(args[0], '@' + f))
            return [1.0 if (t < i0 if f == 'BEFORE' else t >= i0) else 0.0 for t in range(lo, hi + 1)]
        if f == 'SEAS':
            q = _const(args[0])
            fld = 'MONTH' if ppy == 12 else 'QUARTER'
            return [1.0 if _period_field(t, fld) == q else 0.0 for t in range(lo, hi + 1)]
        if f in ('YEAR', 'QUARTER', 'MONTH'):
            return [_period_field(t, f) for t in range(lo, hi + 1)]
        if f == 'ELEM':
            i0 = _period_idx(_sarg(args[1], '@ELEM'))
            v = evaluate(args[0], get, i0, i0, ppy)[0]
            return [v] * (hi - lo + 1)
        if f in ('RECODE', 'IIF'):
            c = evaluate(args[0], get, lo, hi, ppy)
            a = evaluate(args[1], get, lo, hi, ppy)
            b = evaluate(args[2], get, lo, hi, ppy)
            return [NAN if cc != cc else (aa if cc else bb) for cc, aa, bb in zip(c, a, b)]
        if f in ('NAN', 'NA2'):   # @nan(x, y): x, with missing values replaced by y
            a = evaluate(args[0], get, lo, hi, ppy)
            b = evaluate(args[1], get, lo, hi, ppy)
            return [bb if aa != aa else aa for aa, bb in zip(a, b)]
        if f == 'ISNA':
            return [1.0 if v != v else 0.0 for v in evaluate(args[0], get, lo, hi, ppy)]
        if f in ('MAX', 'MIN') and len(args) == 2 and args[1][0] != 'str':
            a = evaluate(args[0], get, lo, hi, ppy)
            b = evaluate(args[1], get, lo, hi, ppy)
            g = max if f == 'MAX' else min
            return [NAN if (x != x or y != y) else g(x, y) for x, y in zip(a, b)]
        if f in ('ROUND', 'FLOOR', 'CEILING', 'CEIL', 'INT') and len(args) == 1:
            g = {'ROUND': _round_half_away, 'FLOOR': math.floor, 'CEILING': math.ceil, 'CEIL': math.ceil, 'INT': int}[f]
            return [float(g(v)) if v == v else NAN for v in evaluate(args[0], get, lo, hi, ppy)]
        if f in ('LOG10',):
            return [math.log10(v) if v > 0 else NAN for v in evaluate(args[0], get, lo, hi, ppy)]
        if f in ('INV',):
            return [1.0 / v if v else NAN for v in evaluate(args[0], get, lo, hi, ppy)]
        if f in ('LAG',):
            n = int(_const(args[1])) if len(args) > 1 else 1
            return evaluate(args[0], get, lo - n, hi - n, ppy)
        r = _eviews_extra(f, args, get, lo, hi, ppy)
        if r is not None:
            return r
        raise EvalError('unsupported function %s' % node[1])
    raise EvalError('bad node')


# ---------------------------------------------------------------------------
# The rest of the EViews series functions (Command Reference, "Operator and Function Reference")


# ---------------------------------------------------------------------------


def _round_half_away(v):
    return math.copysign(math.floor(abs(v) + 0.5), v)


def _nz(xs):
    return [v for v in xs if v == v]


def _mean(xs):
    return sum(xs) / len(xs) if xs else NAN


def _var(xs, ddof):
    n = len(xs)
    if n - ddof <= 0:
        return NAN
    m = sum(xs) / n
    return sum((v - m) ** 2 for v in xs) / (n - ddof)


def _median(xs):
    xs = sorted(xs)
    n = len(xs)
    if not n:
        return NAN
    return xs[n // 2] if n % 2 else (xs[n // 2 - 1] + xs[n // 2]) / 2


def _quantile(xs, q):   # Cleveland definition (as EViews)
    xs = sorted(xs)
    n = len(xs)
    if not n:
        return NAN
    pos = q * n - 0.5
    if pos <= 0:
        return xs[0]
    if pos >= n - 1:
        return xs[-1]
    i = int(math.floor(pos))
    return xs[i] + (pos - i) * (xs[i + 1] - xs[i])


def _skew(xs):
    n = len(xs)
    if n < 2:
        return NAN
    m = sum(xs) / n
    sd = math.sqrt(sum((v - m) ** 2 for v in xs) / n)
    return sum(((v - m) / sd) ** 3 for v in xs) / n if sd else NAN


def _kurt(xs):
    n = len(xs)
    if n < 2:
        return NAN
    m = sum(xs) / n
    sd = math.sqrt(sum((v - m) ** 2 for v in xs) / n)
    return sum(((v - m) / sd) ** 4 for v in xs) / n if sd else NAN


def _cov(xs, ys, ddof):
    pr = [(a, b) for a, b in zip(xs, ys) if a == a and b == b]
    n = len(pr)
    if n - ddof <= 0:
        return NAN
    ma, mb = sum(a for a, _ in pr) / n, sum(b for _, b in pr) / n
    return sum((a - ma) * (b - mb) for a, b in pr) / (n - ddof)


def _cor(xs, ys):
    c = _cov(xs, ys, 0)
    pr = [(a, b) for a, b in zip(xs, ys) if a == a and b == b]
    va, vb = _var([a for a, _ in pr], 0), _var([b for _, b in pr], 0)
    return c / math.sqrt(va * vb) if va and vb and va == va and vb == vb else NAN


_STAT1 = {   # name -> function of the non-missing values
    'SUM': lambda x: sum(x), 'AV': _mean, 'MEAN': _mean, 'MEDIAN': _median,
    'STDEV': lambda x: math.sqrt(_var(x, 1)) if len(x) > 1 else NAN, 'STDEVS': lambda x: math.sqrt(_var(x, 1)) if len(x) > 1 else NAN,
    'STDEVP': lambda x: math.sqrt(_var(x, 0)) if x else NAN,
    'VAR': lambda x: _var(x, 0), 'VARP': lambda x: _var(x, 0), 'VARS': lambda x: _var(x, 1),
    'MAX': lambda x: max(x) if x else NAN, 'MIN': lambda x: min(x) if x else NAN,
    'SUMSQ': lambda x: sum(v * v for v in x), 'SKEW': _skew, 'KURT': _kurt,
    'PROD': lambda x: math.prod(x) if x else NAN,
}


_STAT2 = {'COV': lambda x, y: _cov(x, y, 0), 'COVP': lambda x, y: _cov(x, y, 0), 'COVS': lambda x, y: _cov(x, y, 1),
          'COR': _cor, 'INNER': lambda x, y: sum(a * b for a, b in zip(x, y) if a == a and b == b)}


def _sample_vals(args, k, get, ppy):
    """Whole-workfile values of args[0] (and args[1] for two-series stats), restricted to an optional sample."""
    T = len(PERIODS['keys'])
    xs = [evaluate(a, get, 0, T - 1, ppy) for a in args[:k]]
    if len(args) > k:
        m = _sample_mask(_sarg(args[k], 'sample'), 0, T - 1)
        xs = [[v if mm else NAN for v, mm in zip(x, m)] for x in xs]
    return xs


def _normcdf(x):
    return 0.5 * math.erfc(-x / math.sqrt(2))


def _normq(p):
    if not 0 < p < 1:
        return NAN if not (p == 0 or p == 1) else (-float('inf') if p == 0 else float('inf'))
    lo, hi = -40.0, 40.0
    for _ in range(200):
        mid = (lo + hi) / 2
        if _normcdf(mid) < p:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2


def _elem1(f):
    """Element-by-element functions of one argument."""
    E = {
        'FACT': lambda v: float(math.factorial(int(v))) if v >= 0 and v == int(v) and v < 171 else NAN,
        'FACTLOG': lambda v: math.lgamma(v + 1) if v >= 0 else NAN,
        'EXPM1': math.expm1, 'LOG1P': lambda v: math.log1p(v) if v > -1 else NAN,
        'LOG1MEXP': lambda v: math.log(-math.expm1(v)) if v < 0 else NAN,
        'SIGN': lambda v: float((v > 0) - (v < 0)),
        'LOGIT': lambda v: 1 / (1 + math.exp(-v)) if v > -700 else 0.0,
        'GAMMA': lambda v: math.gamma(v) if v > 0 or v != int(v) else NAN,
        'GAMMALOG': lambda v: math.lgamma(v) if v > 0 else NAN,
        'SIN': math.sin, 'COS': math.cos, 'TAN': math.tan,
        'ASIN': lambda v: math.asin(v) if -1 <= v <= 1 else NAN, 'ACOS': lambda v: math.acos(v) if -1 <= v <= 1 else NAN,
        'ATAN': math.atan,
        'CNORM': _normcdf, 'DNORM': lambda v: math.exp(-v * v / 2) / math.sqrt(2 * math.pi), 'QNORM': _normq,
        'CLOGISTIC': lambda v: 1 / (1 + math.exp(-v)) if v > -700 else 0.0,
        'DLOGISTIC': lambda v: math.exp(-v) / (1 + math.exp(-v)) ** 2 if abs(v) < 700 else 0.0,
        'QLOGISTIC': lambda v: math.log(v / (1 - v)) if 0 < v < 1 else NAN,
        'ERF': math.erf, 'ERFC': math.erfc,
        'ISNA': None,
    }
    return E.get(f)


def _eviews_extra(f, args, get, lo, hi, ppy):
    n_out = hi - lo + 1
    T = len(PERIODS['keys'])

    def ev(a, l=lo, h=hi):
        return evaluate(a, get, l, h, ppy)

    def safe(g, xs):
        out = []
        for v in xs:
            try:
                out.append(g(v) if v == v else NAN)
            except (ValueError, OverflowError, ZeroDivisionError):
                out.append(NAN)
        return out

    # numeric constants
    if f in ('PI',) and not args:
        return [math.pi] * n_out
    if f in ('E',) and not args:
        return [math.e] * n_out
    if f in ('NA',) and not args:
        return [NAN] * n_out
    if f == 'OBSNUM':
        return [float(t + 1) for t in range(lo, hi + 1)]
    if f == 'TRENDC':
        return [float(t) for t in range(lo, hi + 1)]
    if f == 'TRENDBR':
        b = _period_idx(_sarg(args[0], '@TRENDBR'))
        return [float(max(0, t - b)) for t in range(lo, hi + 1)]
    # one-argument element functions
    g = _elem1(f)
    if g is not None and len(args) == 1:
        return safe(g, ev(args[0]))
    # two-argument element functions
    if f in ('MOD', 'POW', 'POWM1', 'POW1PM1', 'LOGX', 'ATAN2', 'EQNA', 'NEQNA'):
        a, b = ev(args[0]), ev(args[1])
        out = []
        for x, y in zip(a, b):
            if f == 'EQNA':
                out.append(1.0 if (x == y or (x != x and y != y)) else 0.0)
                continue
            if f == 'NEQNA':
                out.append(0.0 if (x == y or (x != x and y != y)) else 1.0)
                continue
            if x != x or y != y:
                out.append(NAN)
                continue
            try:
                out.append({'MOD': lambda: math.fmod(x, y), 'POW': lambda: _pow(x, y), 'POWM1': lambda: _pow(x, y) - 1,
                            'POW1PM1': lambda: _pow(1 + x, y) - 1, 'LOGX': lambda: math.log(x) / math.log(y),
                            'ATAN2': lambda: math.atan2(x, y)}[f]())
            except (ValueError, ZeroDivisionError, OverflowError):
                out.append(NAN)
        return out
    if f in ('ROUND', 'FLOOR', 'CEILING', 'CEIL') and len(args) == 2:
        x, n = ev(args[0]), _const(args[1])
        if f == 'ROUND':     # documented: n=2 rounds to the nearest 100, n=-2 to the nearest 0.01
            sc = 10.0 ** n
            return [_round_half_away(v / sc) * sc if v == v else NAN for v in x]
        sc = 10.0 ** n       # documented: @floor(@pi,2) = 3.14
        g2 = math.floor if f == 'FLOOR' else math.ceil
        return [g2(v * sc) / sc if v == v else NAN for v in x]
    if f == 'BOUNDS':
        x, a, b = ev(args[0]), ev(args[1]), ev(args[2])
        return [NAN if NAN in (v,) or v != v else min(max(v, aa), bb) for v, aa, bb in zip(x, a, b)]
    if f == 'BETWEEN':
        x, a, b = ev(args[0]), ev(args[1]), ev(args[2])
        return [NAN if v != v else (1.0 if aa <= v <= bb else 0.0) for v, aa, bb in zip(x, a, b)]
    if f == 'INLIST':
        vals = {float(t) for t in _sarg(args[1], '@INLIST').replace(',', ' ').split()}
        return [NAN if v != v else (1.0 if v in vals else 0.0) for v in ev(args[0])]
    if f == 'IFF':
        c, a, b = ev(args[0]), ev(args[1]), ev(args[2])
        return [NAN if cc != cc else (aa if cc else bb) for cc, aa, bb in zip(c, a, b)]
    if f == 'BRIDGE':   # fill NAs with the last non-missing value
        xs = ev(args[0], 0, hi)
        last = NAN
        out = []
        for v in xs:
            if v == v:
                last = v
            out.append(last)
        return out[lo:] if lo >= 0 else [NAN] * (-lo) + out
    if f == 'YTD':      # cumulative sum within the calendar year
        xs = ev(args[0], 0, hi)
        out, acc, yr = [], 0.0, None
        for t, v in enumerate(xs):
            y = PERIODS['keys'][t][0] if t < T else None
            if y != yr:
                acc, yr = 0.0, y
            acc += v if v == v else 0.0
            out.append(acc)
        return out[lo:] if lo >= 0 else [NAN] * (-lo) + out
    if f in ('DEMEAN', 'DETREND'):
        x = _sample_vals(args, 1, get, ppy)[0]
        full = ev(args[0], 0, T - 1)
        ts = [t for t, v in enumerate(x) if v == v]
        if f == 'DEMEAN':
            m = _mean(_nz(x))
            res = [v - m for v in full]
        else:
            if len(ts) < 2:
                return [NAN] * n_out
            mt, mv = _mean(ts), _mean([x[t] for t in ts])
            b = sum((t - mt) * (x[t] - mv) for t in ts) / sum((t - mt) ** 2 for t in ts)
            res = [v - (mv + b * (t - mt)) for t, v in enumerate(full)]
        return [res[t] if 0 <= t < T else NAN for t in range(lo, hi + 1)]
    # descriptive statistics over the workfile or a sample -> the same value in every period
    if f in _STAT1 and (len(args) == 1 or (len(args) == 2 and args[1][0] == 'str')):
        v = _STAT1[f](_nz(_sample_vals(args, 1, get, ppy)[0]))
        return [v] * n_out
    if f in ('OBS', 'NAS'):
        x = _sample_vals(args, 1, get, ppy)[0]
        m = _sample_mask(_sarg(args[1], 'sample'), 0, T - 1) if len(args) > 1 else [1] * T
        c = sum(1 for v, mm in zip(x, m) if mm and (v == v) == (f == 'OBS'))
        return [float(c)] * n_out
    if f in _STAT2 and (len(args) == 2 or (len(args) == 3 and args[2][0] == 'str')):
        x, y = _sample_vals(args, 2, get, ppy)
        return [_STAT2[f](x, y)] * n_out
    if f in ('QUANTILE',):
        x = _sample_vals([args[0]] + list(args[2:]), 1, get, ppy)[0]
        return [_quantile(_nz(x), _const(args[1]))] * n_out
    if f in ('FIRST', 'LAST'):
        x = _nz(_sample_vals(args, 1, get, ppy)[0])
        return [(x[0] if f == 'FIRST' else x[-1]) if x else NAN] * n_out
    # moving (rolling) statistics: @mov* propagate NAs, @m* skip them
    m = re.match(r'^(MOV|M)(SUM|AV|AVC|STDEV|STDEVS|STDEVP|VAR|VARS|VARP|MAX|MIN|MEDIAN|SUMSQ|SKEW|KURT|OBS|NAS|COV|COVS|COVP|COR|INNER)$', f)
    if m and f not in ('MAX', 'MIN', 'MEDIAN'):
        prop, st = m.group(1) == 'MOV', m.group(2)
        if st in _STAT2:
            n = int(_const(args[2]))
            xs = [ev(args[0], lo - n + 1, hi), ev(args[1], lo - n + 1, hi)]
            out = []
            for i in range(n - 1, len(xs[0])):
                a, b = xs[0][i - n + 1:i + 1], xs[1][i - n + 1:i + 1]
                out.append(NAN if prop and any(v != v for v in a + b) else _STAT2[st](a, b))
            return out
        n = int(_const(args[1]))
        if st == 'AVC':     # centred; even n: window n+1 with half weight at both ends
            if n % 2:
                h = n // 2
                w = [1.0] * n
            else:
                h = n // 2
                w = [0.5] + [1.0] * (n - 1) + [0.5]
            xs = ev(args[0], lo - h, hi + h)
            out = []
            for i in range(n_out):
                win = xs[i:i + len(w)]
                if prop and any(v != v for v in win):
                    out.append(NAN)
                    continue
                pr = [(v, ww) for v, ww in zip(win, w) if v == v]
                out.append(sum(v * ww for v, ww in pr) / sum(ww for _, ww in pr) if pr else NAN)
            return out
        xs = ev(args[0], lo - n + 1, hi)
        out = []
        for i in range(n - 1, len(xs)):
            win = xs[i - n + 1:i + 1]
            if st == 'NAS':
                out.append(float(sum(1 for v in win if v != v)))
                continue
            if st == 'OBS':
                out.append(float(sum(1 for v in win if v == v)))
                continue
            if prop and any(v != v for v in win):
                out.append(NAN)
                continue
            nz = _nz(win)
            out.append(_STAT1['MEAN' if st == 'AV' else st](nz) if nz else NAN)
        return out
    # cumulative statistics (NAs skipped), forward @cum* or backward @cumb*, optional sample
    m = re.match(r'^CUM(B?)(SUM|PROD|MEAN|STDEV|STDEVS|STDEVP|VAR|VARS|VARP|MAX|MIN|SUMSQ|OBS|NAS|MEDIAN|QUANTILE)$', f)
    if m:
        back, st = m.group(1) == 'B', m.group(2)
        q = _const(args[1]) if st == 'QUANTILE' else None
        rest = args[2:] if st == 'QUANTILE' else args[1:]
        full = ev(args[0], 0, T - 1)
        mask = _sample_mask(_sarg(rest[0], 'sample'), 0, T - 1) if rest else [1.0] * T
        idx = [t for t in range(T) if mask[t]]
        res = [NAN] * T
        seq = idx[::-1] if back else idx
        acc = []
        for t in seq:
            v = full[t]
            if st == 'NAS':
                acc.append(v)
                res[t] = float(sum(1 for z in acc if z != z))
                continue
            if v == v:
                acc.append(v)
            if st == 'OBS':
                res[t] = float(len(acc))
            elif st == 'QUANTILE':
                res[t] = _quantile(acc, q)
            elif acc:
                res[t] = _STAT1['MEAN' if st == 'MEAN' else st](acc)
        return [res[t] if 0 <= t < T else NAN for t in range(lo, hi + 1)]
    return None


# ---- functions the user defines, e.g. "YOY(X) = X / X(-4) - 1": expanded into the formulas when they are read
USER_FUNCS = {}


def define_functions(lines):
    """Replace the user's function definitions with these lines ("NAME(A, B) = expression", one per line).
    Returns a list of (line, error) for the lines that could not be read."""
    USER_FUNCS.clear()
    bad = []
    for ln in lines:
        ln = ln.strip()
        if not ln or ln.startswith(("'", '#')):
            continue
        m = re.match(r'^\s*@?([A-Za-z_][\w$.]*)\s*\(([^()]*)\)\s*=\s*(.+)$', ln)
        if not m:
            bad.append((ln, 'write it as NAME(X) = expression, e.g. YOY(X) = X / X(-4) - 1'))
            continue
        name = m.group(1).upper()
        params = [p.strip().upper() for p in m.group(2).split(',') if p.strip()]
        try:
            body = parse_expr(tokenize(m.group(3)))
        except ParseError as e:
            bad.append((ln, str(e)))
            continue
        if not params:
            bad.append((ln, 'name at least one argument, e.g. %s(X)' % name))
            continue
        USER_FUNCS[name] = (params, body, ln)
    return bad


def _shift(node, k):
    """The same expression k periods later (k < 0: earlier): every variable's lag moves by k."""
    if not k or not isinstance(node, tuple):
        return node
    if node[0] == 'var':
        return ('var', node[1], node[2] + k)
    if node[0] == 'neg':
        return ('neg', _shift(node[1], k))
    if node[0] == 'bin':
        return ('bin', node[1], _shift(node[2], k), _shift(node[3], k))
    if node[0] == 'call':
        return ('call', node[1], [_shift(a, k) for a in node[2]])
    return node


def expand_user(node, depth=0):
    """Replace calls to the user's functions by their bodies, the arguments put in (lags included:
    X(-1) inside YOY applied to GDP becomes GDP(-1))."""
    if not USER_FUNCS or not isinstance(node, tuple) or depth > 20:
        return node
    k = node[0]
    if k == 'neg':
        return ('neg', expand_user(node[1], depth))
    if k == 'bin':
        return ('bin', node[1], expand_user(node[2], depth), expand_user(node[3], depth))
    if k == 'call':
        args = [expand_user(a, depth) for a in node[2]]
        f = USER_FUNCS.get(node[1].lstrip('@'))
        if f and len(args) == len(f[0]):
            sub = dict(zip(f[0], args))

            def put(n):
                if not isinstance(n, tuple):
                    return n
                if n[0] == 'var' and n[1] in sub:
                    return _shift(sub[n[1]], n[2])
                if n[0] == 'neg':
                    return ('neg', put(n[1]))
                if n[0] == 'bin':
                    return ('bin', n[1], put(n[2]), put(n[3]))
                if n[0] == 'call':
                    return ('call', n[1], [put(a) for a in n[2]])
                return n
            return expand_user(put(f[1]), depth + 1)
        return ('call', node[1], args)
    return node


# ---- functions the user writes in Python: def YOY(x): return x / x.shift(4) - 1
USER_PY = {}


class Series:
    """A series as a Python function sees it: one value per period from the first period of the data,
    NaN = missing. Arithmetic works value by value (x / x.shift(4) - 1), numpy accepts it (np.log(x)),
    and x[t] is the value in period t."""
    __slots__ = ('v',)

    def __init__(self, values):
        self.v = [float(x) if x is not None else NAN for x in values]

    def __len__(self):
        return len(self.v)

    def __iter__(self):
        return iter(self.v)

    def __getitem__(self, i):
        return Series(self.v[i]) if isinstance(i, slice) else self.v[i]

    def __array__(self, dtype=None, copy=None):
        import numpy as np
        return np.array(self.v, dtype=dtype or float)

    def __repr__(self):
        return 'Series(%s)' % self.v

    def _op(self, o, f):
        def safe(a, b):
            try:
                r = f(a, b)
                return NAN if isinstance(r, complex) else r
            except (ZeroDivisionError, OverflowError, ValueError):
                return NAN
        if isinstance(o, (Series, list, tuple)) or hasattr(o, 'tolist'):
            ov = o.v if isinstance(o, Series) else (o.tolist() if hasattr(o, 'tolist') else list(o))
            if len(ov) != len(self.v):
                raise EvalError('series of different lengths (%d and %d)' % (len(self.v), len(ov)))
            return Series(safe(a, b) for a, b in zip(self.v, ov))
        return Series(safe(a, o) for a in self.v)

    def __add__(self, o): return self._op(o, lambda a, b: a + b)
    def __radd__(self, o): return self._op(o, lambda a, b: b + a)
    def __sub__(self, o): return self._op(o, lambda a, b: a - b)
    def __rsub__(self, o): return self._op(o, lambda a, b: b - a)
    def __mul__(self, o): return self._op(o, lambda a, b: a * b)
    def __rmul__(self, o): return self._op(o, lambda a, b: b * a)
    def __truediv__(self, o): return self._op(o, lambda a, b: a / b)
    def __rtruediv__(self, o): return self._op(o, lambda a, b: b / a)
    def __pow__(self, o): return self._op(o, lambda a, b: a ** b)
    def __rpow__(self, o): return self._op(o, lambda a, b: b ** a)
    def __neg__(self): return Series(-a for a in self.v)
    def __abs__(self): return Series(abs(a) for a in self.v)
    def __lt__(self, o): return self._op(o, lambda a, b: NAN if a != a or b != b else float(a < b))
    def __gt__(self, o): return self._op(o, lambda a, b: NAN if a != a or b != b else float(a > b))
    def __le__(self, o): return self._op(o, lambda a, b: NAN if a != a or b != b else float(a <= b))
    def __ge__(self, o): return self._op(o, lambda a, b: NAN if a != a or b != b else float(a >= b))

    def shift(self, k=1):
        """The value k periods earlier (like pandas: x.shift(4) is x four periods ago)."""
        k = int(k)
        n = len(self.v)
        if k >= 0:
            return Series([NAN] * min(k, n) + self.v[:max(0, n - k)])
        return Series(self.v[-k:] + [NAN] * min(-k, n))

    lag = shift

    def lead(self, k=1):
        return self.shift(-k)

    def diff(self, k=1):
        return self - self.shift(k)

    def pct_change(self, k=1):
        return self / self.shift(k) - 1

    def log(self):
        return Series(_log(a) for a in self.v)

    def exp(self):
        return Series(_exp(a) for a in self.v)

    def tolist(self):
        return list(self.v)

    @property
    def values(self):
        return list(self.v)


def _as_series(x):
    return x if isinstance(x, Series) else Series(x.tolist() if hasattr(x, 'tolist') else x)


def _py_namespace():
    import builtins
    ns = {'__builtins__': builtins, 'math': math, 'nan': NAN, 'NAN': NAN, 'Series': Series,
          'lag': lambda x, k=1: _as_series(x).shift(k), 'lead': lambda x, k=1: _as_series(x).shift(-k),
          'diff': lambda x, k=1: _as_series(x).diff(k), 'pct': lambda x, k=1: _as_series(x).pct_change(k),
          'log': lambda x: _as_series(x).log() if hasattr(x, '__len__') else _log(x),
          'exp': lambda x: _as_series(x).exp() if hasattr(x, '__len__') else _exp(x),
          'sqrt': lambda x: Series(_sq(a) for a in _as_series(x)) if hasattr(x, '__len__') else _sq(x),
          'iif': lambda c, a, b: Series((NAN if cc != cc else (aa if cc else bb)) for cc, aa, bb in zip(
              _as_series(c), _as_series(a) if hasattr(a, '__len__') else [a] * len(c),
              _as_series(b) if hasattr(b, '__len__') else [b] * len(c)))}
    try:
        import numpy
        ns['np'] = ns['numpy'] = numpy
    except ImportError:
        pass
    return ns


def define_python(code):
    """Read the user's Python functions. Every top-level `def NAME(...)` becomes the function NAME (any case)
    in the equations. Returns (names, errors)."""
    import ast as _ast
    USER_PY.clear()
    code = (code or '').replace('\t', '    ')
    if not code.strip():
        return [], []
    try:
        tree = _ast.parse(code)
    except SyntaxError as e:
        return [], [('line %s' % e.lineno, 'Python cannot read it: %s' % e.msg)]
    ns = _py_namespace()
    try:
        exec(compile(tree, '<your functions>', 'exec'), ns)
    except Exception as e:
        return [], [('running your code', '%s: %s' % (type(e).__name__, e))]
    names = []
    for node in tree.body:
        if isinstance(node, (_ast.FunctionDef,)) and not node.name.startswith('_'):
            USER_PY[node.name.upper()] = ns[node.name]
            names.append(node.name.upper())
    if not names:
        return [], [('your code', 'no function found: write one as  def NAME(x): return ...')]
    return names, []


def _call_python(f, args, get, lo, hi, ppy):
    """Call a Python function: each argument as a whole series from the first period up to `hi` (a plain
    number stays a number); keep periods lo..hi of what it returns."""
    fn = USER_PY[f]
    vals = []
    for a in args:
        if a[0] == 'num':
            vals.append(float(a[1]))
        elif a[0] == 'neg' and a[1][0] == 'num':
            vals.append(-float(a[1][1]))
        elif a[0] == 'str':
            vals.append(a[1])
        else:
            vals.append(Series(evaluate(a, get, 0, hi, ppy)))
    try:
        r = fn(*vals)
    except EvalError:
        raise
    except Exception as e:
        raise EvalError('your Python function %s failed: %s: %s' % (f, type(e).__name__, e))
    if isinstance(r, Series):
        r = r.v
    elif hasattr(r, 'tolist'):
        r = r.tolist()
    if isinstance(r, (int, float)):
        return [float(r)] * (hi - lo + 1)
    try:
        r = [float(x) if x is not None else NAN for x in r]
    except (TypeError, ValueError):
        raise EvalError('your Python function %s must return a series or a number' % f)
    if len(r) != hi + 1:
        raise EvalError('your Python function %s returned %d values, expected %d (one per period)'
                        % (f, len(r), hi + 1))
    return r[lo:hi + 1]


def unknown_functions(node, cache={}):
    """Names of the functions in this expression that the evaluator does not know (and nobody defined)."""
    out = []

    def probe(name):
        if name in cache:
            return cache[name]
        known = False
        for nargs in (1, 2, 3, 0):
            try:
                evaluate(('call', name, [('num', 1.0)] * nargs), lambda v: [1.0] * 400, 10, 10, 4)
                known = True
            except EvalError as e:
                if not str(e).startswith('unsupported function'):
                    known = True
            except Exception:
                known = True
            if known:
                break
        cache[name] = known
        return known

    def walk(n):
        if not isinstance(n, tuple):
            return
        if n[0] == 'call':
            nm = n[1].lstrip('@')
            if nm not in USER_FUNCS and nm not in USER_PY and n[1] not in out and not probe(n[1]):
                out.append(n[1])
            for a in n[2]:
                walk(a)
        elif n[0] == 'neg':
            walk(n[1])
        elif n[0] == 'bin':
            walk(n[2])
            walk(n[3])
    walk(node)
    return out
