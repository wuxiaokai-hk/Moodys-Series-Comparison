"""The Model: the two scenarios plus the equations. Gaps, contributions of each input, add-factors,
and the solver that re-solves the equations (impact, attribution, importance)."""
import math
import time
from array import array
from collections import defaultdict, deque

from engine.files import NAN, infer_ppy, parse_period
from engine.formulas import EvalError, _exp, compile_expr, evaluate, set_periods
from engine.equations import _eq_sig, ast_text
from engine.graph import _scc_order


# --------------------------------------------------------------------------
# The comparison engine


# --------------------------------------------------------------------------


def _sum(xs):
    return sum(v for v in xs if v == v)


def _sumabs(xs):
    return sum(abs(v) for v in xs if v == v)


def ast_contemp(node, out=None):
    """Variables used at lag 0 (same-period dependencies)."""
    if out is None:
        out = set()
    k = node[0]
    if k == 'var':
        if node[2] == 0:
            out.add(node[1])
    elif k == 'neg':
        ast_contemp(node[1], out)
    elif k == 'bin':
        ast_contemp(node[2], out)
        ast_contemp(node[3], out)
    elif k == 'call':
        for a in node[2]:
            ast_contemp(a, out)
    return out


def lhs_form(eq):
    l, t = eq.lhs, eq.target
    if l == ('var', t, 0):
        return 'level'
    if l[0] == 'call' and len(l[2]) == 1 and l[2][0] == ('var', t, 0):
        f = l[1].lstrip('@')
        if f == 'DLOG':
            return 'dlog'
        if f in ('LOG', 'LN'):
            return 'log'
        if f == 'D':
            return 'd'
    return 'generic'


def parse_shock(s):
    """'1%' -> ('pct', 1.0); '0.25' or '+0.25' -> ('abs', 0.25); None -> None (use scenario B)."""
    if not s:
        return None
    s = s.strip()
    if s.endswith('%'):
        return ('pct', float(s[:-1]))
    return ('abs', float(s))


class Model:
    def __init__(self, A, B, eqs=None, addlinks=None, start=None, end=None, tol=1e-6,
                 geo_sep='auto', adj_threshold=0.25, meta=None, verbose=True, af_suffix='_A', exog=None,
                 eqs_b=None):
        t0 = time.time()
        self.unsettled = []          # same-period loops that could not be solved: (variables, period)
        self.A, self.B = A, B
        self.tol = tol
        self.geo_sep = geo_sep
        self.adj_threshold = adj_threshold
        self.verbose = verbose
        keys = sorted(set(A.keys) | set(B.keys))
        self.keys = keys
        self.labels = [A.keys.get(k) or B.keys.get(k) for k in keys]
        self.ppy = infer_ppy(keys)
        T = self.T = len(keys)
        kidx = {k: i for i, k in enumerate(keys)}
        set_periods(keys)
        self.a = self._align(A, kidx, T)
        self.b = self._align(B, kidx, T)
        self.desc = dict(B.desc)
        self.desc.update(A.desc)
        if meta:
            self.desc.update(meta)
        self.eqs = dict(eqs or {})
        self._detect_geo(geo_sep, af_suffix)
        # variables the modeller set exogenously: keep their equation for display, but treat them as
        # assumptions (no equation): never re-solved, so shocks stop there
        # scenario B may have its own equations: compare them with A's, variable by variable
        self.eqs_b, self.eq_status, self.eqs_b_all = {}, {}, None
        if eqs_b is not None:
            self.eqs_b_all = dict(eqs_b)
            for n in set(self.eqs) | set(eqs_b):
                ea, eb = self.eqs.get(n), eqs_b.get(n)
                if ea is not None and eb is not None:
                    if _eq_sig(ea) != _eq_sig(eb):
                        self.eq_status[n] = 'changed'
                        if eb.evaluable:
                            self.eqs_b[n] = eb
                elif ea is not None:
                    self.eq_status[n] = 'only_a'      # B sets it directly: shows up as its add-factor
                else:
                    self.eq_status[n] = 'only_b'      # A sets it directly: use B's formula for both
                    self.eqs[n] = eb
        self.exog = {}
        self.exog_missing = []
        for n in (exog or ()):
            if n in self.eqs:
                self.exog[n] = self.eqs.pop(n)
                self.eqs_b.pop(n, None)
            else:
                self.exog_missing.append(n)
        self.addlinks = addlinks or {}
        self.has_eqs = bool(self.eqs)
        self.common = sorted(set(self.a) & set(self.b))
        self.only_a = sorted(set(self.a) - set(self.b))
        self.only_b = sorted(set(self.b) - set(self.a))

        self.first_div = {}
        for n in self.common:
            fd = self._first_div(self.a[n], self.b[n])
            if fd is not None:
                self.first_div[n] = fd
        lab2i = {lab: i for i, lab in enumerate(self.labels)}

        def find_label(s):
            if s is None:
                return None
            if s in lab2i:
                return lab2i[s]
            p = parse_period(s)
            if p and p[0] in kidx:
                return kidx[p[0]]
            if p and p[0][1] == 5:                 # a date typed for quarterly or monthly data
                y, mo = p[0][0], p[0][2] // 100
                for k in ((y, 2, (mo - 1) // 3 + 1), (y, 3, mo), (y, 1, 0)):
                    if k in kidx:
                        return kidx[k]
            raise SystemExit('period %r not found; data runs %s .. %s'
                             % (s, self.labels[0], self.labels[-1]))
        ws = find_label(start)
        we = find_label(end)
        if ws is None:
            ws = min(self.first_div.values()) if self.first_div else 0
        if we is None:
            # the last period where both scenarios have data (a scenario that stops earlier sets the end)
            last = -1
            for n in self.common:
                a, b = self.a[n], self.b[n]
                for t in range(T - 1, last, -1):
                    if a[t] == a[t] and b[t] == b[t]:
                        last = t
                        break
            we = last if last >= ws else T - 1
        if we < ws:
            raise SystemExit('end period is before start period')
        self.ws, self.we = ws, we

        # graph
        self.parents = {}
        for t, e in self.eqs.items():
            ds = [d for d in e.drivers if d != t]
            if t in self.eqs_b:
                ds += [d for d in self.eqs_b[t].drivers if d != t and d not in ds]
            self.parents[t] = ds
        self.children = defaultdict(list)
        for t, ps in self.parents.items():
            for p in ps:
                self.children[p].append(t)

        # add-factors: series named like <target>_A, or linked with @ADD
        self.af_suffixes = [s.strip().upper() for s in (af_suffix or '').split(',') if s.strip()]
        allnames = set(self.a) | set(self.b)
        self.af, self.af_series = {}, set()
        for t, e in self.eqs.items():
            for d in e.drivers:
                if self.is_af_name(d):
                    self.af_series.add(d)
                    self.af.setdefault(t, d)
            if t in self.af:
                continue
            for c in self._af_cands(t):
                if c in allnames:
                    self.af[t] = c
                    self.af_series.add(c)
                    break

        self.stats = {}
        for n in self.common:
            st = self._stats(n)
            if st:
                self.stats[n] = st
        self.differs = {n for n, st in self.stats.items() if st['differs']}
        self.differs_any = set(self.first_div)
        self._resid, self._dd, self._lform, self._contemp = {}, {}, {}, {}
        self.load_secs = time.time() - t0

    # ---- helpers
    def _align(self, sc, kidx, T):
        out = {}
        maps = [[kidx[k] for k in blk] for blk in sc.blocks]
        template = array('d', [NAN]) * T
        for name, (bid, arr) in sc.series.items():
            full = array('d', template)
            for i, v in zip(maps[bid], arr):
                full[i] = v
            out[name] = full
        return out

    def is_af_name(self, d):
        for s in self.af_suffixes:
            if d.endswith(s):
                return True
            if self.geo_sep and self.geo_sep in d and d.rsplit(self.geo_sep, 1)[0].endswith(s):
                return True
        return False

    def _af_cands(self, t):
        out = []
        if t in self.addlinks:
            out.append(self.addlinks[t])
        for s in self.af_suffixes:
            out.append(t + s)
            if self.geo_sep and self.geo_sep in t:
                st, g = t.rsplit(self.geo_sep, 1)
                out.append(st + s + self.geo_sep + g)
        return out

    def _first_div(self, a, b):
        tol = self.tol
        for t in range(self.T):
            x, y = a[t], b[t]
            if x == x and y == y and abs(y - x) > tol * max(1.0, abs(x)):
                return t
        return None

    def _scale(self, a, b=None):
        for s in (a, b):
            if s is None:
                continue
            ds = [s[t] - s[t - 1] for t in range(1, len(s)) if s[t] == s[t] and s[t - 1] == s[t - 1]]
            if len(ds) >= 3:
                try:
                    m = sum(ds) / len(ds)
                    sd = math.sqrt(sum((d - m) ** 2 for d in ds) / (len(ds) - 1))
                except OverflowError:          # values far too big to square: as volatile as can be
                    sd = float('inf')
                if sd > 1e-12 and sd == sd:
                    return sd
        lv = [abs(v) for v in a if v == v]
        base = (sum(lv) / len(lv)) if lv else 0.0
        return max(base * 0.01, 1e-12)

    def _stats(self, n):
        a, b = self.a[n], self.b[n]
        maxabs, tmax, last, cnt = 0.0, -1, -1, 0
        for t in range(self.ws, self.we + 1):
            x, y = a[t], b[t]
            if x != x or y != y:
                continue
            cnt += 1
            last = t
            d = abs(y - x)
            if d > maxabs:
                maxabs, tmax = d, t
        if cnt == 0:
            return None
        if tmax < 0:
            tmax = last
        dmax = b[tmax] - a[tmax]
        dend = b[last] - a[last]
        pmax = dmax / abs(a[tmax]) * 100 if a[tmax] != 0 else NAN
        pend = dend / abs(a[last]) * 100 if a[last] != 0 else NAN
        differs = maxabs > self.tol * max(1.0, abs(a[tmax])) and n in self.first_div
        return dict(maxabs=maxabs, dmax=dmax, tmax=tmax, dend=dend, pmax=pmax, pend=pend,
                    tend=last, score=min(1e6, maxabs / self._scale(a, b)) if differs else 0.0, differs=differs,
                    first=self.first_div.get(n))

    def _base_name(self, n):
        """Add-factor series are grouped with the variable they adjust (FC_IUSA_A -> FC_IUSA)."""
        for suf in getattr(self, 'af_suffixes', ()):
            if n.endswith(suf) and n[:-len(suf)] and (n[:-len(suf)] in self.a or n[:-len(suf)] in self.b
                                                     or n[:-len(suf)] in self.eqs):
                return n[:-len(suf)]
        return n

    def _detect_geo(self, sep, af_suffix):
        """Find the geography separator and the geography codes.
        A name's last token (after the separator) counts as a geography code only if the same token
        ends the names of at least 3 different concepts, e.g. FGDP_ICAN, FLBR_ICAN, FHPI_ICAN.
        So A_B_ICAN -> concept A_B, geography ICAN; but FRATE_10Y -> no geography."""
        names = set(self.a) | set(self.b) | set(self.eqs)
        afs = {x.strip().upper().lstrip('_.') for x in (af_suffix or '').split(',') if x.strip()}
        best = None
        for sp in (['.', '_'] if sep in (None, '', 'auto') else [sep]):
            stems = defaultdict(set)
            for n in names:
                if sp in n:
                    st, g = n.rsplit(sp, 1)
                    if g and st and g not in afs:
                        stems[g].add(st)
            codes = {g for g, ss in stems.items() if len(ss) >= 3}
            cover = sum(1 for n in names if sp in n and n.rsplit(sp, 1)[1] in codes)
            if best is None or cover > best[2]:
                best = (sp, codes, cover)
        self.geo_sep, self.geo_codes, self.geo_cover = best if best and best[2] else (
            (sep if sep not in (None, '', 'auto') else '.'), set(), 0)

    def geo(self, n):
        n = self._base_name(n)
        if self.geo_sep and self.geo_sep in n:
            g = n.rsplit(self.geo_sep, 1)[1]
            if g in self.geo_codes:
                return g
        return ''

    def stem(self, n):
        n = self._base_name(n)
        if self.geo_sep and self.geo_sep in n:
            st, g = n.rsplit(self.geo_sep, 1)
            if g in self.geo_codes:
                return st
        return n

    def series(self, n, which):
        s = (self.a if which == 'a' else self.b).get(n)
        if s is None:
            s = (self.b if which == 'a' else self.a).get(n)
        return s

    def af_label(self, n):
        st = self.eq_status.get(n)
        if st == 'changed':
            return 'equation changed: %s' % n
        if st == 'only_a':
            return 'equation dropped in B: %s' % n
        if st == 'only_b':
            return 'equation added in B: %s' % n
        return 'add-factor on %s' % n

    def kind(self, n):
        """X potential exogenous (no equation), F add-factor series, Q equation differs between the
        scenarios, A equation whose change comes mostly from its add-factor/residual, E explained by its
        equation, N not evaluable, - no equations."""
        if not self.has_eqs:
            return '-'
        if n in self.eq_status and n in self.eqs and n in self.differs_any:
            return 'Q'
        if n in self.af_series and n not in self.eqs:
            return 'F'
        eq = self.eqs.get(n)
        if eq is None:
            return 'X'
        if not eq.evaluable:
            return 'N'
        d = self.dyn(n)
        if d is None or 'error' in d:
            return 'N'
        if n in self.differs and d['af_share'] >= self.adj_threshold:
            return 'A'
        return 'E'

    def _getter(self, which):
        prim, sec = (self.a, self.b) if which == 'a' else (self.b, self.a)

        def get(n):
            s = prim.get(n)
            if s is None:
                s = sec.get(n)
            if s is None:
                raise EvalError('series %s is not in the data' % n)
            return s
        return get

    # ---- residuals (= add-factor + equation error) in each scenario
    def resid(self, n, which):
        key = (n, which)
        r = self._resid.get(key)
        if r is None:
            eq = self.eqs_b[n] if (which == 'b' and n in self.eqs_b) else self.eqs[n]
            g = self._getter(which)
            l = evaluate(eq.lhs, g, self.ws, self.we, self.ppy)
            rh = evaluate(eq.rhs, g, self.ws, self.we, self.ppy)
            r = ([x - y for x, y in zip(l, rh)], l)
            self._resid[key] = r
        return r[0]

    def resid_changed(self, n):
        if n in self.eqs_b or self.eq_status.get(n) in ('only_a', 'only_b'):
            return True
        ra = self.resid(n, 'a')
        rb = self.resid(n, 'b')
        la = self._resid[(n, 'a')][1]
        for x, y, l in zip(ra, rb, la):
            if x == x and y == y and abs(y - x) > self.tol * max(1.0, abs(l) if l == l else 1.0):
                return True
        return False

    # ---- model simulation (solve equations period by period)
    def _form(self, n, eq=None):
        key = (n, id(eq)) if eq is not None else n
        f = self._lform.get(key)
        if f is None:
            eq = eq or self.eqs[n]
            # Y also appears on the right-hand side in the same quarter (e.g. @MOVAV(Y,4)):
            # both sides must be solved together
            f = 'implicit' if n in ast_contemp(eq.rhs) else lhs_form(eq)
            self._lform[key] = f
        return f

    def _cont(self, n):
        c = self._contemp.get(n)
        if c is None:
            e = self.eqs[n]
            c = ast_contemp(e.rhs) | (ast_contemp(e.lhs) - {n})
            if n in self.eqs_b:
                e2 = self.eqs_b[n]
                c = c | ast_contemp(e2.rhs) | (ast_contemp(e2.lhs) - {n})
            self._contemp[n] = c
        return c

    def _order(self, nodes):
        ns = set(nodes)
        preds = {n: [p for p in self._cont(n) if p in ns and p != n] for n in nodes}
        succ = defaultdict(list)
        indeg = {n: len(preds[n]) for n in nodes}
        for n, ps in preds.items():
            for p in ps:
                succ[p].append(n)
        q = deque(sorted(n for n in nodes if indeg[n] == 0))
        order = []
        while q:
            u = q.popleft()
            order.append(u)
            for v in succ[u]:
                indeg[v] -= 1
                if indeg[v] == 0:
                    q.append(v)
        done = set(order)
        cyclic = [n for n in nodes if n not in done]
        return order, cyclic

    def _solve(self, n, get, arr, t, res, eq=None):
        eq = eq or self.eqs[n]
        f = self._form(n, eq if eq is not self.eqs.get(n) else None)
        if f == 'implicit':
            y = self._secant_implicit(eq, get, arr, t, res)
            arr[t] = y
            return y
        target = self._e1(eq.rhs, get, t) + res
        if f == 'level':
            y = target
        elif f == 'dlog':
            y = arr[t - 1] * _exp(target) if t > 0 else NAN
        elif f == 'log':
            y = _exp(target)
        elif f == 'd':
            y = arr[t - 1] + target if t > 0 else NAN
        else:
            y = self._secant(eq, get, arr, t, target)
        arr[t] = y
        return y

    def _secant_implicit(self, eq, get, arr, t, res):
        """Solve LHS(y) - RHS(y) - res = 0 when y appears on both sides in the same quarter."""
        def fn(y):
            arr[t] = y
            return self._e1(eq.lhs, get, t) - self._e1(eq.rhs, get, t) - res
        y0 = arr[t]
        if y0 != y0:
            y0 = arr[t - 1] if t > 0 and arr[t - 1] == arr[t - 1] else 1.0
        f0 = fn(y0)
        if f0 != f0:
            return NAN
        if abs(f0) < 1e-13 * (1 + abs(y0)):
            return y0
        y1 = y0 * (1 + 1e-4) + 1e-8
        f1 = fn(y1)
        for _ in range(60):
            if f1 != f1 or f1 == f0:
                break
            y2 = y1 - f1 * (y1 - y0) / (f1 - f0)
            y0, f0, y1 = y1, f1, y2
            f1 = fn(y1)
            if abs(f1) < 1e-12 * (1 + abs(y1)) or abs(y1 - y0) < 1e-13 * (1 + abs(y1)):
                break
        return y1

    def _e1(self, node, get, t):
        """One period of a formula, through its compiled function (made once per formula)."""
        cc = self.__dict__.setdefault('_cfn', {})
        f = cc.get(id(node), 0)
        if f == 0:
            f = cc[id(node)] = (compile_expr(node, self.ppy), node)
        if f[0] is None:
            return evaluate(node, get, t, t, self.ppy)[0]
        try:
            return f[0](get, t)
        except (ZeroDivisionError, OverflowError, ValueError, TypeError):
            return evaluate(node, get, t, t, self.ppy)[0]

    def _secant(self, eq, get, arr, t, target):
        def fn(y):
            arr[t] = y
            return self._e1(eq.lhs, get, t) - target
        y0 = arr[t]
        if y0 != y0:
            y0 = arr[t - 1] if t > 0 and arr[t - 1] == arr[t - 1] else 1.0
        f0 = fn(y0)
        if f0 != f0:
            return NAN
        if abs(f0) < 1e-13 * (1 + abs(target)):
            return y0
        y1 = y0 * (1 + 1e-4) + 1e-8
        f1 = fn(y1)
        for _ in range(50):
            if f1 != f1 or f1 == f0:
                break
            y2 = y1 - f1 * (y1 - y0) / (f1 - f0)
            y0, f0, y1 = y1, f1, y2
            f1 = fn(y1)
            if abs(f1) < 1e-12 * (1 + abs(target)) or abs(y1 - y0) < 1e-13 * (1 + abs(y1)):
                break
        return y1

    def simulate(self, nodes, override=None, resid_b=()):
        """Re-solve `nodes` over the window. Everything else is fixed at scenario-A values,
        except series in `override` (name -> array). Residuals/add-factors come from A,
        except for equations in `resid_b`, which use scenario B's."""
        override = override or {}
        nodes = [n for n in nodes if n in self.eqs and self.eqs[n].evaluable and n not in override]
        sim = {}
        for n in nodes:
            s = self.series(n, 'b' if n in resid_b else 'a')
            if s is None:
                raise EvalError('series %s is not in the data' % n)
            sim[n] = array('d', s)
        res = {}
        for n in nodes:
            if n in resid_b:
                rb, ra = self.resid(n, 'b'), self.resid(n, 'a')
                if any(x != x for x in rb):
                    # B's add-factor cannot be worked out in some periods (a B input is missing there):
                    # keep A's add-factor in those periods so B's formula still runs, rather than
                    # pinning the variable to its B data
                    rb = [x if x == x else y for x, y in zip(rb, ra)]
                res[n] = rb
            else:
                res[n] = self.resid(n, 'a')
        # switching a variable's add-factor to B also switches its formula to B's, where they differ
        eqb = {n: self.eqs_b[n] for n in nodes if n in resid_b and n in self.eqs_b}
        A, B = self.a, self.b

        def get(name):
            s = sim.get(name)
            if s is None:
                s = override.get(name)
                if s is None:
                    s = A.get(name)
                    if s is None:
                        s = B.get(name)
                        if s is None:
                            raise EvalError('series %s is not in the data' % name)
            return s
        # Solve in dependency order, one block at a time: a variable outside any same-period loop is solved
        # once; each loop is iterated on its own until it settles. (Iterating every loop together, with
        # everything downstream of any loop, made big models very slow.)
        blocks = self._blocks(nodes)
        # each formula bound to its series once; the usual forms (y = ..., dlog(y), log(y), d(y)) done here
        cc = self.__dict__.setdefault('_cbind', {})
        fast = {}
        for n in nodes:
            form = self._form(n, eqb.get(n))
            if form not in ('level', 'dlog', 'log', 'd'):
                continue
            eq = eqb.get(n) or self.eqs[n]
            mk = cc.get(id(eq.rhs), 0)
            if mk == 0:
                mk = cc[id(eq.rhs)] = (compile_expr(eq.rhs, self.ppy, bind=True), eq.rhs)
            if mk[0] is not None:
                try:
                    fast[n] = (form, mk[0](get))
                except EvalError:
                    pass

        def step(n, t, r):
            fs = fast.get(n)
            if fs is not None:
                form, fn = fs
                arr = sim[n]
                try:
                    v = fn(t) + r
                except (ZeroDivisionError, OverflowError, ValueError, TypeError):
                    return self._solve(n, get, arr, t, r, eqb.get(n))
                if form == 'level':
                    y = v
                elif form == 'dlog':
                    y = arr[t - 1] * _exp(v) if t > 0 else NAN
                elif form == 'log':
                    y = _exp(v)
                else:
                    y = arr[t - 1] + v if t > 0 else NAN
                arr[t] = y
                return y
            return self._solve(n, get, sim[n], t, r, eqb.get(n))

        ws = self.ws
        for t in range(ws, self.we + 1):
            i = t - ws
            for blk in blocks:
                if len(blk) == 1:
                    n = blk[0]
                    r = res[n][i]
                    if r == r:                      # NaN residual = equation cannot be computed here (e.g. no
                        step(n, t, r)               # lag yet): keep the data value
                    continue
                start = [sim[n][t] for n in blk]
                ok = False
                for _ in range(200):
                    mx = 0.0
                    for n in blk:
                        r = res[n][i]
                        if r != r:
                            continue
                        old = sim[n][t]
                        new = step(n, t, r)
                        if new == new and old == old:
                            mx = max(mx, abs(new - old) / (1.0 + abs(old)))
                        elif new != new and old == old:
                            mx = math.inf
                    if mx < 1e-11:
                        ok = True
                        break
                    if mx > 1e12:                   # running away: stop early
                        break
                if not ok and not self._newton(blk, t, i, res, sim, step, start):
                    for n in blk:                   # the loop has no answer we can find: leave a hole, say so
                        sim[n][t] = NAN
                    self.unsettled.append((tuple(blk), self.labels[t]))
        return sim

    def _newton(self, blk, t, i, res, sim, step, start):
        """Solve a same-period loop that plain iteration cannot (e.g. y = a + 1.5*y): Newton's method with
        a numerical Jacobian, from the values before solving. True if it settled."""
        live = [n for n in blk if res[n][i] == res[n][i]]
        m = len(live)
        if not m or m > 60:
            return False
        v = [s for n, s in zip(blk, start) if res[n][i] == res[n][i]]
        if any(x != x for x in v):
            return False

        def F(v):                                   # f(v) - v, each equation evaluated at v
            for n, x in zip(live, v):
                sim[n][t] = x
            out = []
            for n, x in zip(live, v):
                try:
                    y = step(n, t, res[n][i])
                except Exception:
                    y = NAN
                sim[n][t] = x
                out.append(y - x)
            return out
        for _ in range(60):
            f = F(v)
            if any(x != x or abs(x) == math.inf for x in f):
                return False
            if max(abs(x) / (1.0 + abs(y)) for x, y in zip(f, v)) < 1e-11:
                for n, x in zip(live, v):
                    sim[n][t] = x
                return True
            J = []
            for k in range(m):
                h = 1e-7 * (1.0 + abs(v[k]))
                w = list(v)
                w[k] += h
                fk = F(w)
                J.append([(a - b) / h for a, b in zip(fk, f)])   # column k
            A = [[J[k][j] for k in range(m)] + [-f[j]] for j in range(m)]
            for c in range(m):                      # Gaussian elimination with pivoting
                p = max(range(c, m), key=lambda r: abs(A[r][c]))
                if abs(A[p][c]) < 1e-300:
                    return False
                A[c], A[p] = A[p], A[c]
                for r in range(c + 1, m):
                    q = A[r][c] / A[c][c]
                    if q:
                        for k in range(c, m + 1):
                            A[r][k] -= q * A[c][k]
            dx = [0.0] * m
            for r in range(m - 1, -1, -1):
                dx[r] = (A[r][m] - sum(A[r][k] * dx[k] for k in range(r + 1, m))) / A[r][r]
            v = [a + b for a, b in zip(v, dx)]
        return False

    def _blocks(self, nodes):
        """Same-period loops (strongly connected components) of `nodes`, upstream first.
        Inside a loop, variables are ordered so that most links run forward (faster convergence)."""
        ns = set(nodes)
        preds = {n: [p for p in self._cont(n) if p in ns and p != n] for n in nodes}
        out = []
        for c in _scc_order(list(nodes), preds):
            if len(c) > 2:                       # depth-first post-order on inputs: inputs before users,
                cs, seen, placed = set(c), set(), []   # except the links that close the loop
                for r in c:
                    if r in seen:
                        continue
                    seen.add(r)
                    work = [(r, iter(preds[r]))]
                    while work:
                        v, it = work[-1]
                        for w in it:
                            if w in cs and w not in seen:
                                seen.add(w)
                                work.append((w, iter(preds[w])))
                                break
                        else:
                            work.pop()
                            placed.append(v)
                c = placed
            out.append(list(c))
        return out

    # ---- contributions of each driver to the gap (B - A) of one variable
    def dyn(self, n, periods=False):
        d = self._dd.get(n)
        if d is not None and (not periods or 'error' in d or 'contrib' in d):
            return d
        eq = self.eqs.get(n)
        if eq is None or not eq.evaluable:
            return None
        try:
            d = self._dyn(eq, periods)
        except EvalError as e:
            d = {'error': str(e)}
        except IndexError:
            d = {'error': 'a function has too few arguments, e.g. @movav needs (series, n)'}
        except (ValueError, ZeroDivisionError, OverflowError, TypeError) as e:
            d = {'error': 'evaluation failed: %s' % e}
        self._dd[n] = d
        return d

    def _dyn(self, eq, periods):
        n = eq.target
        ws, we = self.ws, self.we
        A, Bv = self.series(n, 'a'), self.series(n, 'b')
        if A is None:
            raise EvalError('series %s is not in the data' % n)
        rng = range(ws, we + 1)
        gap = [Bv[t] - A[t] for t in rng]
        base = self.simulate([n])[n]
        fit = max([abs(base[t] - A[t]) / (1.0 + abs(A[t])) for t in rng if base[t] == base[t] and A[t] == A[t]] or [NAN])
        if fit != fit:
            raise EvalError('equation gives missing values over the window')
        drivers = []
        for d in eq.rhs_vars + eq.lhs_vars[1:]:
            if d != n and d in self.differs_any and d not in drivers:
                drivers.append(d)
        contrib = {}
        af = None
        if n in self.eqs_b:
            # the equation itself differs: average every effect over the two equations, so inputs that
            # only B's (or only A's) formula uses still get their share
            for d in eq.rhs_vars + eq.lhs_vars[1:] + self.eqs_b[n].rhs_vars + self.eqs_b[n].lhs_vars[1:]:
                if d != n and d in self.differs_any and d not in drivers:
                    drivers.append(d)
            allb = {d: self.series(d, 'b') for d in drivers}
            base_b = self.simulate([n], resid_b={n})[n]                 # B equation, A inputs
            full_a = self.simulate([n], override=allb)[n]               # A equation, B inputs
            full_b = self.simulate([n], override=allb, resid_b={n})[n]  # B equation, B inputs (= B data)
            for d in drivers:
                sa = self.simulate([n], override={d: allb[d]})[n]
                sb = self.simulate([n], override={d: allb[d]}, resid_b={n})[n]
                contrib[d] = [0.5 * ((sa[t] - base[t]) + (sb[t] - base_b[t])) for t in rng]
            af = [0.5 * ((base_b[t] - base[t]) + (full_b[t] - full_a[t])) for t in rng]
        else:
            for d in drivers:
                s = self.simulate([n], override={d: self.series(d, 'b')})[n]
                contrib[d] = [s[t] - base[t] for t in rng]
        if af is None and self.resid_changed(n):
            s = self.simulate([n], resid_b={n})[n]
            af = [s[t] - base[t] for t in rng]
            big = max([abs(g) for g in gap if g == g] + [0.0])
            lvl = max([abs(A[t]) for t in rng if A[t] == A[t]] + [1.0])
            if max([abs(v) for v in af if v == v] + [0.0]) < max(1e-3 * big, self.tol * lvl):
                af = None  # rounding noise, not a real add-factor change
        inter = []
        for i, g in enumerate(gap):
            c = sum(v[i] for v in contrib.values() if v[i] == v[i])
            if af and af[i] == af[i]:
                c += af[i]
            inter.append(g - c)
        iend = max([i for i, g in enumerate(gap) if g == g] or [-1])
        if iend < 0:
            raise EvalError('no overlapping data in the window')
        ge = gap[iend]

        def sh(v):
            return v / ge if abs(ge) > 1e-12 * max(1.0, abs(A[ws + iend])) else None
        end = {d: c[iend] for d, c in contrib.items()}
        afe = af[iend] if af else 0.0
        absd = sum(_sumabs(c) for c in contrib.values())
        absaf = _sumabs(af) if af else 0.0
        out = dict(target=n, lhs=ast_text(eq.lhs), iend=iend, gap_end=ge, end=end, af_end=afe,
                   inter_end=inter[iend], shares={d: sh(v) for d, v in end.items()},
                   af_share_end=sh(afe) if af else None, formula_share_end=sh(sum(end.values())),
                   af_share=absaf / (absaf + absd) if absaf + absd > 1e-15 else 0.0,
                   af_name=self.af.get(n), af_changed=af is not None, fit_err=fit,
                   pgap=gap, pf=[sum(c[i] for c in contrib.values() if c[i] == c[i]) for i in range(len(gap))],
                   paf=af)
        big = max([abs(g) for g in gap if g == g] + [0.0])
        lim = max(1e-3 * big, 1e-12)
        out['pshare'] = {d: [int(round(1000 * c[i] / g)) if (g == g and c[i] == c[i] and abs(g) > lim) else None
                             for i, g in enumerate(gap)] for d, c in contrib.items()}
        out['pafshare'] = [int(round(1000 * v / g)) if (af and g == g and v == v and abs(g) > lim) else None
                           for v, g in zip(af or [], gap)] if af else None
        if periods:
            out.update(contrib=contrib, af=af, inter=inter, gap=gap)
        return out

    def change_class(self, n):
        """D = changed directly (an assumption, an add-factor series, or its equation's add-factor changed);
        M = moved only through its formula (same equation, same add-factor, its inputs moved);
        U = cannot tell (equation not evaluable); '' = no equations loaded."""
        if not self.has_eqs:
            return ''
        k = self.kind(n)
        if k in ('X', 'F', 'Q'):
            return 'D'
        if k == 'N':
            return 'U'
        d = self.dyn(n)
        return 'D' if d and d.get('af_changed') else 'M'

    def share(self, child, parent):
        d = self.dyn(child)
        if not d or 'error' in d:
            return None
        return d['shares'].get(parent)

    # ---- graph walks
    def descendants(self, x):
        seen, q = {x}, deque([x])
        while q:
            u = q.popleft()
            for v in self.children.get(u, ()):
                if v not in seen:
                    seen.add(v)
                    q.append(v)
        seen.discard(x)
        return seen

    def ancestors(self, y):
        seen, q = {y}, deque([y])
        while q:
            u = q.popleft()
            for v in self.parents.get(u, ()):
                if v not in seen:
                    seen.add(v)
                    q.append(v)
        seen.discard(y)
        return seen

    # ---- impact of X on Y (multi-equation simulation)
    def impact(self, x, y=None, shock=None):
        """Re-run the equations between X and Y with only X changed (to its scenario-B path,
        or by a hypothetical shock). Returns (effects dict name -> list over window, info)."""
        desc = self.descendants(x)
        if y is not None:
            nodes = desc & (self.ancestors(y) | {y})
        else:
            nodes = desc
        ev = [n for n in nodes if n in self.eqs and self.eqs[n].evaluable]
        blocked = sorted(n for n in nodes if n not in self.eqs or not self.eqs[n].evaluable)
        xa = self.series(x, 'a')
        if xa is None:
            raise EvalError('%s is not in the data' % x)
        if shock is None:
            xo = self.series(x, 'b')
        else:
            xo = array('d', xa)
            for t in range(self.ws, self.we + 1):
                xo[t] = xa[t] * (1 + shock[1] / 100.0) if shock[0] == 'pct' else xa[t] + shock[1]
        base = self.simulate(ev)
        sim = self.simulate(ev, override={x: xo})
        rng = range(self.ws, self.we + 1)
        eff = {n: [sim[n][t] - base[n][t] for t in rng] for n in ev}
        eff[x] = [xo[t] - xa[t] for t in rng]
        return eff, {'nodes': len(ev), 'blocked': blocked}

    def sources(self, y):
        """Scenario shocks upstream of Y: changed assumptions / add-factor series / data for
        equations that cannot be evaluated, and equations whose add-factor (residual) changed."""
        anc = self.ancestors(y) | {y}
        out = []
        for s in anc:
            ev = s in self.eqs and self.eqs[s].evaluable
            if not ev and s in self.differs_any and s != y:
                out.append(('data', s))
            elif ev and self.resid_changed(s):
                d = self.dyn(s)
                if d and 'error' not in d and d['af_changed']:
                    out.append(('addfactor', s))
        return out, anc

    def attribute(self, y):
        """Split Y's gap into the effect of each upstream scenario shock."""
        srcs, anc = self.sources(y)
        if y not in self.eqs or not self.eqs[y].evaluable:
            raise EvalError('%s has no evaluable equation' % y)
        nodes = [n for n in anc if n in self.eqs and self.eqs[n].evaluable]
        base = self.simulate(nodes)[y]
        rng = range(self.ws, self.we + 1)
        res = []
        for kind, s in srcs:
            sub = (self.descendants(s) | {s}) & anc if kind == 'addfactor' else self.descendants(s) & anc
            sub = [n for n in sub if n in self.eqs and self.eqs[n].evaluable]
            if kind == 'data':
                sim = self.simulate(sub, override={s: self.series(s, 'b')})
            else:
                sim = self.simulate(sub, resid_b={s})
            yy = sim.get(y, base)
            res.append((kind, s, [yy[t] - base[t] for t in rng]))
        allb = {s for k, s in srcs if k == 'data'}
        sim = self.simulate(nodes, override={s: self.series(s, 'b') for s in allb},
                            resid_b={s for k, s in srcs if k == 'addfactor'})
        joint = [sim[y][t] - base[t] for t in rng]
        A, Bv = self.series(y, 'a'), self.series(y, 'b')
        gap = [Bv[t] - A[t] for t in rng]
        return res, joint, gap

    # ---- influence: how many variables a change in X reaches, and by how much
    def reach_counts(self):
        """Number of variables each variable feeds, directly or indirectly (via the equations)."""
        if getattr(self, '_reach', None) is not None:
            return self._reach
        nodes = sorted(set(self.children) | set(self.eqs) | set(self.a) | set(self.b))
        idx = {n: i for i, n in enumerate(nodes)}
        ch = [[idx[c] for c in self.children.get(n, ()) if c in idx] for n in nodes]
        # iterative Tarjan SCC (components come out in reverse topological order)
        N = len(nodes)
        index, low, onst, comp = [None] * N, [0] * N, [False] * N, [-1] * N
        stack, comps, counter = [], [], 0
        for root in range(N):
            if index[root] is not None:
                continue
            work = [(root, 0)]
            while work:
                v, pi = work.pop()
                if pi == 0:
                    index[v] = low[v] = counter
                    counter += 1
                    stack.append(v)
                    onst[v] = True
                recurse = False
                for k in range(pi, len(ch[v])):
                    w = ch[v][k]
                    if index[w] is None:
                        work.append((v, k + 1))
                        work.append((w, 0))
                        recurse = True
                        break
                    elif onst[w]:
                        low[v] = min(low[v], index[w])
                if recurse:
                    continue
                if low[v] == index[v]:
                    c = []
                    while True:
                        w = stack.pop()
                        onst[w] = False
                        comp[w] = len(comps)
                        c.append(w)
                        if w == v:
                            break
                    comps.append(c)
                if work:
                    u = work[-1][0]
                    low[u] = min(low[u], low[v])
        # reach bitsets per component, children components come first
        reach = [0] * len(comps)
        for ci, c in enumerate(comps):
            bits = 0
            for v in c:
                for w in ch[v]:
                    cw = comp[w]
                    bits |= reach[cw] | (1 << w)
            if len(c) > 1:
                for v in c:
                    bits |= 1 << v
            reach[ci] = bits
        out = {}
        for n, i in idx.items():
            b = reach[comp[i]] & ~(1 << i)
            out[n] = bin(b).count('1')
        self._reach = out
        return out

    def af_target(self, x):
        """If x is an add-factor series attached to an equation (not written inside it), its target."""
        if not hasattr(self, '_af_rev'):
            self._af_rev = {v: k for k, v in self.af.items() if v not in self.eqs[k].drivers}
        return self._af_rev.get(x)

    def shock_mode(self, x, shock):
        """How to apply 'X changes as in scenario B': an add-factor series or an equation driven mostly by
        its add-factor is shocked through its add-factor (the equation is still re-solved)."""
        if shock is None:
            t = self.af_target(x)
            if t:
                return 'addfactor', t
            if x in self.eqs and self.eqs[x].evaluable and self.kind(x) in ('A', 'Q'):
                return 'addfactor', x
        return 'series', x

    def impact_addfactor(self, t):
        nodes = self.descendants(t) | {t}
        ev = [n for n in nodes if n in self.eqs and self.eqs[n].evaluable]
        blocked = sorted(n for n in nodes if n not in self.eqs or not self.eqs[n].evaluable)
        base = self.simulate(ev)
        sim = self.simulate(ev, resid_b={t})
        rng = range(self.ws, self.we + 1)
        return {n: [sim[n][i] - base[n][i] for i in rng] for n in ev}, {'nodes': len(ev), 'blocked': blocked}

    def influence(self, x, shock=None, thr=0.01):
        """Change X (to its scenario-B path, or by a shock), re-solve everything downstream, and
        summarise how many variables move and by how much (% of their scenario-A level)."""
        mode, tgt = self.shock_mode(x, shock)
        if mode == 'addfactor':
            eff, info = self.impact_addfactor(tgt)
        else:
            eff, info = self.impact(x, None, shock)
        rng = list(range(self.ws, self.we + 1))
        rows = []
        for n, e in eff.items():
            if n == x and mode != 'addfactor':
                continue
            a = self.series(n, 'a')
            mx, mxp, tm = 0.0, 0.0, None
            for i, t in enumerate(rng):
                v = e[i]
                if v != v or a[t] != a[t]:
                    continue
                p = abs(v) / abs(a[t]) * 100 if a[t] else (0.0 if v == 0 else float('inf'))
                if p > mxp:
                    mx, mxp, tm = v, p, t
            if tm is not None:
                rows.append((n, mx, mxp if mxp != float('inf') else None, tm, e[-1]))
        moved = [r for r in rows if r[2] is None or r[2] >= thr]
        b1 = sum(1 for r in moved if r[2] is None or r[2] >= 1)
        b2 = sum(1 for r in moved if r[2] is not None and 0.1 <= r[2] < 1)
        b3 = len(moved) - b1 - b2
        moved.sort(key=lambda r: -(r[2] if r[2] is not None else 1e18))
        reach = len(self.descendants(tgt)) + 1 if mode == 'addfactor' else len(self.descendants(x))
        return {'x': x, 'mode': mode, 'target': tgt, 'reach': reach, 'resolved': info['nodes'], 'blocked': len(info['blocked']),
                'moved': len(moved), 'ge1': b1, 'b01': b2, 'b001': b3, 'thr': thr,
                'top': [(n, mx, p, self.labels[t]) for n, mx, p, t, _ in moved[:40]]}

    # ---- ranking helpers
    def ranked(self):
        return sorted(self.differs, key=lambda n: -self.stats[n]['score'])

    def entry_points(self):
        out = [n for n in self.differs if self.kind(n) in ('X', 'A', 'F', 'Q')]
        return sorted(out, key=lambda n: (self.stats[n]['first'], -self.stats[n]['score']))

    def shock_list(self):
        """Scenario shocks, one row each: an add-factor series and the variable it adjusts count once."""
        out, seen = [], set()
        for n in self.entry_points():
            t = self.af_target(n) if self.kind(n) == 'F' else None
            key = t or n
            if key in seen:
                continue
            seen.add(key)
            out.append(n)
        return out

    def downstream(self, x, depth=4):
        dist, prev = {x: 0}, {}
        q = deque([x])
        while q:
            u = q.popleft()
            if dist[u] >= depth:
                continue
            for v in self.children.get(u, ()):
                if v not in dist:
                    dist[v] = dist[u] + 1
                    prev[v] = u
                    q.append(v)
        return dist, prev

    def strongest_path(self, x, y, maxdepth=15):
        import heapq
        INF = float('inf')
        best, prev, hops = {x: 0.0}, {}, {x: 0}
        pq = [(0.0, x)]
        while pq:
            c, u = heapq.heappop(pq)
            if c > best.get(u, INF):
                continue
            if u == y:
                break
            if hops[u] >= maxdepth:
                continue
            for v in self.children.get(u, ()):
                if v not in self.differs_any and v != y:
                    continue
                sh = self.share(v, u)
                w = -math.log(min(1.0, abs(sh))) if sh else 7.0
                if c + w < best.get(v, INF):
                    best[v], prev[v], hops[v] = c + w, u, hops[u] + 1
                    heapq.heappush(pq, (c + w, v))
        if y not in best or y == x:
            return None
        p = [y]
        while p[-1] != x:
            p.append(prev[p[-1]])
        return p[::-1]

    def path_product(self, p):
        prod = 1.0
        for a, b in zip(p, p[1:]):
            sh = self.share(b, a)
            if sh is None:
                return None
            prod *= sh
        return prod

    def paths(self, x, y, k=5, maxdepth=12):
        dist = {x: 0}
        q = deque([x])
        while q:
            u = q.popleft()
            if u == y or dist[u] >= maxdepth:
                continue
            for v in self.children.get(u, ()):
                if v not in dist:
                    dist[v] = dist[u] + 1
                    q.append(v)
        if y not in dist:
            return []
        out = []

        def back(node, acc):
            if len(out) >= k:
                return
            if node == x:
                out.append([x] + acc[::-1])
                return
            for p in self.parents.get(node, ()):
                if dist.get(p) == dist[node] - 1:
                    back(p, acc + [node])
        back(y, [])
        return out

    def ranked_paths(self, x, y, k=5):
        ps = self.paths(x, y, k=40)
        sp = self.strongest_path(x, y)
        if sp and sp not in ps:
            ps.append(sp)

        def key(p):
            v = self.path_product(p)
            return -abs(v) if v is not None else 1
        ps.sort(key=key)
        return ps[:k]
