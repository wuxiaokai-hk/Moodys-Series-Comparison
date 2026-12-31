"""The local app: one page in your browser, all the work done here by the engine.

Upload scenario A, scenario B and the equations; then
  - main differences: the ranking, where scenario B starts, each variable's gap split into its inputs
  - why did it move: the contribution of chosen drivers to chosen results (impact_explain)
  - the full scenario_compare report, built on demand
Everything can be downloaded (CSV, the slides as a page, the full report).

Runs on 127.0.0.1 only; the files stay on this computer, in a temporary folder removed on exit.
"""
import argparse
import csv
import secrets
import io
import json
import os
import shutil
import sys
import tempfile
import threading
import time
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, quote, urlparse

from engine.build import build_model, load_exog
from engine.check import check_model, test_one
from engine.equations import parse_equation_line
from engine import files as _files
from engine.formulas import USER_FUNCS, define_functions, define_python, unknown_functions
from engine.fmt import KIND_TEXT, _r
from compare.commands import _formula_af
from compare.report import build_report
from compare.report_data import _dec_payload
from impact.explain import explain, split_tokens
from impact.page import render as render_slides

ROLES = ('a', 'b', 'eq', 'eqa', 'eqb', 'meta', 'exog', 'py')
ENGINE = threading.Lock()         # one model job at a time: the engine's settings (functions, number format) are shared
SESSIONS, REG = {}, threading.Lock()
IDLE = 3 * 3600                   # a browser's session is dropped after 3 hours without a request
ALLOW_PYTHON = [True]             # off when the app is served to other computers (--host), unless --allow-python
CONTEXT = 8                       # periods of history shown before the window


class Session:
    """What has been uploaded and the model built from it (one user: this is a local app)."""

    def __init__(self):
        self.dir = tempfile.mkdtemp(prefix='scenario_app_')
        self.M = None
        self.eqstats = None
        self.args = None
        self.lock = threading.Lock()
        self.log = []
        self.busy = ''
        # the equation check: settings and what the user changed (kept while the app runs)
        self.opts = {}
        self.mode = 'auto'          # an equation that does not give back the data: 'exog', 'keep' (add-factor) or
        #                             'auto' (keep them if most equations need an add-factor, else exogenous)
        self.tol = 1e-4
        self.do_check = True        # first check that the results are consistent with the formulas
        self.funcs = []             # the user's function definitions, one line each
        self.pycode = ''            # the user's Python functions (typed in the page; uploaded .py files are added)
        self.edits = {}             # variable -> the equation the user wrote instead
        self.choice = {}            # variable -> 'exog' (treat as exogenous) or 'keep' (keep its equation)
        self.check = None

    def apply(self):
        """Put this user's settings into the engine (shared by everybody, so done before each job)."""
        o = self.opts or {}
        _files.DECIMAL[0] = o.get('decimal') if o.get('decimal') in ('.', ',') else None
        _files.DELIM[0] = {'comma': ',', 'semicolon': ';', 'tab': '\t', 'pipe': '|'}.get(o.get('delim'))
        _files.DAY_FIRST[0] = o.get('dates') == 'day'
        define_functions(self.funcs)
        define_python(self.python_code())

    def python_code(self):
        if not ALLOW_PYTHON[0]:
            return ''
        code = self.pycode
        for f in self.files('py'):
            with open(f, encoding='utf-8-sig', errors='replace') as fh:
                code += '\n\n' + fh.read()
        return code

    def files(self, role):
        d = os.path.join(self.dir, role)
        return sorted(os.path.join(d, f) for f in os.listdir(d)) if os.path.isdir(d) else []

    def listing(self):
        return {r: [os.path.basename(p) for p in self.files(r)] for r in ROLES}

    def say(self, m):
        self.log.append(m)
        del self.log[:-200]


class _Tee(io.TextIOBase):
    """Show the engine's progress messages in the page (and still in the terminal)."""

    def __init__(self, sess, orig):
        self.sess, self.orig = sess, orig

    def write(self, s):
        self.orig.write(s)
        for line in s.splitlines():
            if line.strip():
                self.sess.say(line.strip())
        return len(s)

    def flush(self):
        self.orig.flush()


def _model_args(sess, o):
    has = lambda r: bool(sess.files(r))
    split_eq = has('eqa') or has('eqb')
    a = argparse.Namespace(
        a=sess.files('a'), b=sess.files('b'),
        eq=None if split_eq else (sess.files('eq') or None),
        eq_a=(sess.files('eqa') or None) if split_eq else None, eq_b=(sess.files('eqb') or None) if split_eq else None,
        name_a=o.get('name_a') or None, name_b=o.get('name_b') or None, sheet=o.get('sheet') or None,
        meta=(sess.files('meta') or [None])[0], start=o.get('start') or None, end=o.get('end') or None,
        exog=sess.files('exog') or None, af_suffix=o.get('af_suffix') or '_A', geo_sep=o.get('geo_sep') or 'auto',
        tol=1e-6, quiet=False, target=[o['target']] if o.get('target') else None, target_exog=False, area=None,
        adj_threshold=0.25, map_geo=False, map_boxes=40,
        # report options (scenario_compare report defaults)
        embed='auto', max_decomp=50000, context=CONTEXT, focus=None, key=None, key_list=None, summary_n=8,
        importance=True, max_shocks=0, importance_method='fast', influence_n=20, out=None)
    return a


def build(sess):
    """Build the model from the uploads and the user's changes, check every equation against the data and,
    in 'exog' mode, treat the ones that do not give back the data as exogenous."""
    sess.apply()
    ferr = define_functions(sess.funcs)
    pynames, perr = define_python(sess.python_code())
    if not ALLOW_PYTHON[0] and (sess.pycode.strip() or sess.files('py')):
        perr = [('Python functions', 'switched off: this app is shared with other computers (start it with '
                 '--allow-python to allow them)')]
    sess.py = (pynames, perr)
    args = _model_args(sess, sess.opts)
    if sess.edits:
        d = os.path.join(sess.dir, '_edits')
        os.makedirs(d, exist_ok=True)
        f = os.path.join(d, 'edited_equations.txt')
        with open(f, 'w', encoding='utf-8') as fh:
            fh.write('\n'.join(sess.edits.values()) + '\n')
        for k in ('eq', 'eq_a', 'eq_b'):          # last file wins: the edits replace the originals
            if getattr(args, k):
                setattr(args, k, getattr(args, k) + [f])
    up_exog = list(args.exog or [])
    mine = sorted(n for n, c in sess.choice.items() if c == 'exog')
    args.exog = up_exog + mine or None
    M, eqstats, fails = build_model(args)
    if not sess.do_check:
        return _skip_check(sess, M, eqstats, args, ferr, fails)
    chk = check_model(M, sess.tol)
    auto = {}
    eff = sess.mode
    if eff == 'auto':
        c = _counts(chk['rows'])
        eff = 'keep' if c['mismatch'] > 0.5 * max(1, c['ok'] + c['mismatch']) else 'exog'
    if eff == 'exog' and M.has_eqs:
        auto = {r['n']: r for r in chk['rows'] if r['status'] == 'mismatch' and sess.choice.get(r['n']) != 'keep'}
        if auto:
            sess.say('%d equations do not give back the data: treated as exogenous' % len(auto))
            args.exog = up_exog + mine + sorted(auto)
            M, eqstats, fails = build_model(args)
            chk = check_model(M, sess.tol)
    up = set(load_exog(up_exog))
    for r in chk['rows']:
        n = r['n']
        r['edited'] = n in sess.edits
        if r['status'] == 'exogenous':
            a = auto.get(n)
            r['reason'] = 'auto' if a else ('you' if n in mine else ('file' if n in up else 'model'))
            if a:
                r.update(worst=a['worst'], at=a['at'], which=a['which'])
        elif r['status'] == 'mismatch':
            r['reason'] = 'keep'
    chk.update(py_names=pynames, py_errors=perr, pycode=sess.pycode, py_files=[os.path.basename(f) for f in sess.files('py')])
    chk.update(mode=sess.mode, effective=eff, funcs=sess.funcs, func_errors=ferr, fails=fails[:30],
               defined=sorted(USER_FUNCS), counts=_counts(chk['rows']))
    sess.M, sess.eqstats, sess.args, sess.check = M, eqstats, args, chk
    sess.args.key_list = None
    return M


def _skip_check(sess, M, eqstats, args, ferr, fails):
    """Loaded without the check: only the equations that use a function nobody defined are set aside (they
    cannot be computed, so the solver leaves them alone and their values come from the data)."""
    unknown = {}
    for n, e in M.eqs.items():
        unk = unknown_functions(e.rhs) + unknown_functions(e.lhs)
        if unk:
            for f in dict.fromkeys(unk):
                unknown.setdefault(f, []).append(n)
            if e.evaluable:
                e.evaluable = False
                e.why = 'uses %s I do not know: %s' % ('a function' if len(set(unk)) == 1 else 'functions',
                                                       ', '.join(dict.fromkeys(unk)))
    M._dd.clear()
    M._resid.clear()
    sess.M, sess.eqstats, sess.args = M, eqstats, args
    sess.args.key_list = None
    pynames, perr = getattr(sess, 'py', ([], []))
    sess.check = {'py_names': pynames, 'py_errors': perr, 'pycode': sess.pycode,
                  'py_files': [os.path.basename(f) for f in sess.files('py')], 'rows': [], 'unknown': unknown, 'tol': sess.tol, 'mode': sess.mode, 'effective': sess.mode,
                  'funcs': sess.funcs, 'func_errors': ferr, 'fails': fails[:30], 'defined': sorted(USER_FUNCS),
                  'counts': None, 'skipped': True}
    return M


def _counts(rows):
    c = {'ok': 0, 'mismatch': 0, 'cannot': 0, 'auto': 0, 'you': 0, 'file': 0}
    for r in rows:
        if r['status'] == 'exogenous':
            k = r.get('reason') or 'file'
            c[k if k in c else 'file'] += 1
        else:
            c[r['status']] += 1
    return c


def _check_payload(sess):
    chk = sess.check
    rows = [{k: (_r(v, 4) if k in ('worst', 'worst_a', 'worst_b') else v) for k, v in r.items()} for r in chk['rows']]
    for r in rows:
        r['desc'] = sess.M.desc.get(r['n'], '')
        if r['n'] in sess.edits:
            r['text'] = sess.edits[r['n']]
    return {'rows': rows, 'unknown': chk['unknown'], 'tol': chk['tol'], 'mode': chk['mode'],
            'effective': chk['effective'], 'funcs': chk['funcs'],
            'func_errors': chk['func_errors'], 'counts': chk['counts'], 'fails': chk['fails'],
            'skipped': chk.get('skipped', False), 'py_names': chk.get('py_names', []),
            'py_errors': chk.get('py_errors', []), 'pycode': chk.get('pycode', ''), 'py_files': chk.get('py_files', []),
            'defined': chk['defined'], 'edits': sess.edits}


def _test_text(sess, n, text):
    """Try an equation the user wrote, without changing anything."""
    M = sess.M
    define_functions(sess.funcs)
    e = parse_equation_line(text, 'typed')
    if e is None or isinstance(e, tuple):
        return {'status': 'cannot', 'why': 'cannot read it as an equation: write it as  LEFT = RIGHT'}
    out = {'target': e.target}
    if n and e.target != n:
        out['warn'] = 'this equation computes %s, not %s' % (e.target, n)
    for w in ('a', 'b'):
        r = test_one(M, e.target, e, w, sess.tol)
        out[w] = {'status': r['status'], 'worst': _r(r['worst'], 4), 'at': r['at'], 'why': r['why'],
                  'fit': [_r(v) for v in r.get('fit', [])], 'data': [_r(v) for v in r.get('data', [])]}
    order = {'ok': 0, 'mismatch': 1, 'cannot': 2}
    out['status'] = max(out['a']['status'], out['b']['status'], key=lambda x: order[x])
    out['periods'] = M.labels[M.ws:M.we + 1]
    return out


def _summary(sess):
    """What was loaded: quick, nothing is analysed until you choose what to do."""
    M = sess.M
    ne = sum(1 for e in M.eqs.values() if e.evaluable)
    geos = sorted({M.geo(n) for n in M.differs} - {''})
    return {'a': M.A.label, 'b': M.B.label, 'window': [M.labels[M.ws], M.labels[M.we]],
            'series': len(set(M.a) | set(M.b)), 'differ': len(M.differs), 'eqs': len(M.eqs), 'evaluable': ne,
            'has_eqs': bool(M.has_eqs) or bool(sess.check and sess.check['rows']), 'geos': geos,
            'check': sess.check['counts'] if sess.check else None,
            'unknown': sorted(sess.check['unknown']) if sess.check else [], 'mode': sess.mode,
            'effective': sess.check['effective'] if sess.check else sess.mode,
            'periods': M.labels[max(0, M.ws - CONTEXT):M.we + 1], 'wstart': M.ws - max(0, M.ws - CONTEXT),
            'kinds': KIND_TEXT, 'notes': ['A: ' + n for n in M.A.notes] + ['B: ' + n for n in M.B.notes]}


def _shocks(M):
    """Where B starts: the scenario's own changes."""
    shocks = []
    for n in M.shock_list()[:60]:
        s = M.stats[n]
        shocks.append([n, M.desc.get(n, ''), M.kind(n), KIND_TEXT.get(M.kind(n), ''), M.labels[s['first']]
                       if s['first'] is not None else '', _r(s['dmax']), _r(s['pmax'], 4)])
    return {'shocks': shocks, 'nshocks': len(M.shock_list())}


def _influence(M, x, shock):
    """One driver: change it (as in scenario B, or by a shock), re-solve everything downstream,
    and list what moves most."""
    from engine.model import parse_shock
    r = M.influence(x, parse_shock(shock) if shock else None)
    r['top'] = [[n, M.desc.get(n, ''), _r(v), _r(p, 4), lab] for n, v, p, lab in r['top']]
    r['desc'] = M.desc.get(x, '')
    return r


def _top_rows(M, q, limit):
    import re
    names = M.ranked()
    if q.get('geo'):
        names = [n for n in names if M.geo(n) == q['geo'].upper()]
    if q.get('type'):
        names = [n for n in names if M.kind(n) == q['type'].upper()]
    if q.get('match'):
        try:
            rx = re.compile(q['match'], re.I)
        except re.error:
            rx = re.compile(re.escape(q['match']), re.I)
        names = [n for n in names if rx.search(n) or rx.search(M.desc.get(n, ''))]
    total = len(names)
    rows = []
    for n in names[:limit]:
        s = M.stats[n]
        fs, af = _formula_af(M, n) if M.has_eqs else (None, None)
        rows.append([n, M.desc.get(n, ''), M.geo(n), M.kind(n), _r(s['score'], 4), _r(s['dmax']),
                     M.labels[s['tmax']], _r(s['pmax'], 4), _r(s['pend'], 4),
                     M.labels[s['first']] if s['first'] is not None else '', _r(fs, 3), _r(af, 3)])
    return rows, total


def _var(M, n):
    es = max(0, M.ws - CONTEXT)
    a, b = M.series(n, 'a'), M.series(n, 'b')
    out = {'n': n, 'desc': M.desc.get(n, ''), 'kind': M.kind(n) if M.has_eqs else '',
           'a': [_r(v) for v in a[es:M.we + 1]] if a is not None else None,
           'b': [_r(v) for v in b[es:M.we + 1]] if b is not None else None,
           'eq': M.eqs[n].text[:1500] if n in M.eqs else None,
           'why': M.eqs[n].why if n in M.eqs else None,
           'af': M.af.get(n, '')}
    if n in M.eqs and M.eqs[n].evaluable:
        out['dec'] = _dec_payload(M, n)
    if n in M.stats:
        s = M.stats[n]
        out['stat'] = [_r(s['dmax']), M.labels[s['tmax']], _r(s['pmax'], 4), _r(s['pend'], 4),
                       M.labels[s['first']] if s['first'] is not None else '']
    return out


def _shocks_for(M, results):
    """Every scenario shock upstream of these results, as driver names for the 'why' tab."""
    from impact.explain import expand
    names, _ = expand(M, results, skip_af=True)
    seen, out = set(), []
    for y in names:
        if y not in M.eqs:
            continue
        srcs, _ = M.sources(y)
        for kind, s in srcs:
            tok = ('AF:' + s) if kind == 'addfactor' else s
            if tok not in seen:
                seen.add(tok)
                out.append(tok)
    return out


def _get_session(cookie_header):
    """This browser's session (from its cookie), or a new one. Idle sessions are dropped."""
    sid = None
    for part in (cookie_header or '').split(';'):
        k, _, v = part.strip().partition('=')
        if k == 'sa_sid':
            sid = v
    now = time.time()
    with REG:
        for k, (s_, t) in list(SESSIONS.items()):
            if now - t > IDLE and not s_.busy:
                shutil.rmtree(s_.dir, ignore_errors=True)
                del SESSIONS[k]
        if sid in SESSIONS:
            SESSIONS[sid] = (SESSIONS[sid][0], now)
            return SESSIONS[sid][0], None
        sid = secrets.token_urlsafe(16)
        s_ = Session()
        SESSIONS[sid] = (s_, now)
        return s_, sid


def make_handler(fixed, page, multi=False):
    """fixed: one session for everybody (tests); multi=True: one session per browser (a cookie)."""
    class H(BaseHTTPRequestHandler):
        sess, newsid = None, None

        def _bind(self):
            if multi:
                self.sess, self.newsid = _get_session(self.headers.get('Cookie'))
            else:
                self.sess = fixed
            return self.sess

        def log_message(self, *a):
            pass

        def _send(self, body, ctype='application/json', name=None, code=200):
            if isinstance(body, str):
                body = body.encode('utf-8')
            self.send_response(code)
            self.send_header('Content-Type', ctype + '; charset=utf-8')
            self.send_header('Content-Length', str(len(body)))
            if self.newsid:
                self.send_header('Set-Cookie', 'sa_sid=%s; Path=/; HttpOnly; SameSite=Strict' % self.newsid)
            if name:
                self.send_header('Content-Disposition', "attachment; filename*=UTF-8''" + quote(name))
            self.end_headers()
            self.wfile.write(body)

        def _json(self, obj, code=200):
            self._send(json.dumps(obj, allow_nan=False, default=str), code=code)

        def _body(self):
            n = int(self.headers.get('Content-Length') or 0)
            return self.rfile.read(n) if n else b''

        def _need_model(self):
            if self.sess.M is None:
                self._json({'error': 'Load the files first (tab 1).'})
                return False
            return True

        def _work(self, what, fn):
            """Run a long job under the lock, with its progress shown in the page."""
            sess = self.sess
            # wait for the job before (a quick second click, another user); give up only after a long wait
            sess.busy, sess.log = 'Waiting for another job to finish', []
            if not ENGINE.acquire(timeout=1800):
                sess.busy = ''
                return self._json({'error': 'The app is busy with another job. Try again in a minute.'})
            sess.busy, sess.log = what, []
            old = sys.stderr
            sys.stderr = _Tee(sess, old)
            t0 = time.time()
            try:
                sess.apply()
                return fn()
            except SystemExit as e:
                self._json({'error': str(e)})
            except Exception as e:
                traceback.print_exc()
                self._json({'error': '%s: %s' % (type(e).__name__, e)})
            finally:
                sys.stderr = old
                sess.say('%s: done in %.1fs' % (what, time.time() - t0))
                sess.busy = ''
                ENGINE.release()

        def do_GET(self):
            sess = self._bind()
            u = urlparse(self.path)
            q = {k: v[0] for k, v in parse_qs(u.query).items()}
            p = u.path
            if p in ('/', '/index.html'):
                return self._send(page, 'text/html')
            if p == '/api/status':
                return self._json({'busy': sess.busy, 'log': sess.log[-6:], 'files': sess.listing(),
                                   'loaded': sess.M is not None})
            if not self._need_model():
                return
            M = sess.M
            if p == '/api/check':
                return self._json(_check_payload(sess))
            if p == '/api/check.csv':
                f = io.StringIO()
                w = csv.writer(f)
                w.writerow(['variable', 'description', 'status', 'why / reason', 'largest difference (share of level)',
                            'when', 'scenario', 'edited', 'equation'])
                for r in _check_payload(sess)['rows']:
                    w.writerow([r['n'], r['desc'], r['status'], r.get('why') or r.get('reason', ''), r.get('worst'),
                                r.get('at'), r.get('which'), 'yes' if r.get('edited') else '', r['text']])
                return self._send(f.getvalue(), 'text/csv', name='equation_check.csv')
            if p == '/api/equations.txt':
                lines = ["' Equations as used by the app (%s)" % time.strftime('%Y-%m-%d %H:%M')]
                if sess.funcs:
                    lines += ["'", "' Functions defined in the app (expanded into the equations below):"]
                    lines += ["'   " + ln for ln in sess.funcs]
                if sess.check.get('py_names'):
                    lines += ["'", "' Functions written in Python (%s); the code is below:" % ', '.join(sess.check['py_names'])]
                    lines += ["'   " + ln for ln in (sess.pycode or '').splitlines()]
                    for f in sess.files('py'):
                        lines += ["'   # from %s" % os.path.basename(f)]
                        with open(f, encoding='utf-8-sig', errors='replace') as fh:
                            lines += ["'   " + ln for ln in fh.read().splitlines()]
                for r in sess.check['rows']:
                    t = sess.edits.get(r['n'], r['text'])
                    note = {'exogenous': ' (treated as exogenous)', 'cannot': ' (cannot be computed)'}.get(r['status'], '')
                    if r['n'] in sess.edits:
                        note += ' (edited in the app)'
                    if note:
                        lines.append("' %s:%s" % (r['n'], note))
                    lines.append(t)
                return self._send('\n'.join(lines) + '\n', 'text/plain', name='equations_as_used.txt')
            if p == '/api/names':
                return self._json({'names': sorted(set(M.a) | set(M.b))})
            if p == '/api/shocks':
                return self._work('Finding where B starts', lambda: self._json(_shocks(M)))
            if p == '/api/influence':
                x = q.get('x', '').strip().upper()
                if x not in M.a and x not in M.b and x not in M.eqs:
                    return self._json({'error': '%s is not in the data' % x})
                return self._work('Re-solving what %s moves' % x,
                                  lambda: self._json(_influence(M, x, q.get('shock', '').strip())))
            if p == '/api/influence.csv':
                x = q.get('x', '').strip().upper()

                def go():
                    r = _influence(M, x, q.get('shock', '').strip())
                    f = io.StringIO()
                    w = csv.writer(f)
                    w.writerow(['variable', 'description', 'largest effect', 'largest effect % of A', 'when'])
                    w.writerows(r['top'])
                    self._send(f.getvalue(), 'text/csv', name='what_%s_moves.csv' % x.replace('$', ''))
                return self._work('Re-solving what %s moves' % x, go)
            if p == '/api/top':
                rows, total = _top_rows(M, q, int(q.get('n', 100)))
                return self._json({'rows': rows, 'total': total})
            if p == '/api/var':
                n = q.get('n', '').strip().upper()
                if n not in M.a and n not in M.b:
                    return self._json({'error': '%s is not in the data' % n})
                return self._work('Reading ' + n, lambda: self._json(_var(M, n)))
            if p == '/api/top.csv':
                def go():
                    rows, _ = _top_rows(M, q, 10 ** 9)
                    f = io.StringIO()
                    w = csv.writer(f)
                    w.writerow(['series', 'description', 'geo', 'type', 'score', 'max_gap', 'max_gap_period',
                                'max_gap_pct', 'end_gap_pct', 'first_divergence', 'share_from_formula_end',
                                'share_from_addfactor_end'])
                    w.writerows(rows)
                    self._send(f.getvalue(), 'text/csv', name='main_differences.csv')
                return self._work('Writing the ranking', go)
            if p == '/api/var.csv':
                n = q.get('n', '').strip().upper()

                def go():
                    v = _var(M, n)
                    es = max(0, M.ws - CONTEXT)
                    f = io.StringIO()
                    w = csv.writer(f)
                    w.writerow(['period', 'A', 'B', 'B - A'])
                    for i, t in enumerate(range(es, M.we + 1)):
                        a = v['a'][i] if v['a'] else None
                        b = v['b'][i] if v['b'] else None
                        w.writerow([M.labels[t], a, b, None if a is None or b is None else _r(b - a)])
                    d = v.get('dec')
                    if d and 'cols' in d:
                        w.writerow([])
                        w.writerow(['where the gap comes from'] + M.labels[M.ws:M.we + 1])
                        for k, vals in d['cols']:
                            w.writerow(['input ' + k] + vals)
                        if d.get('af'):
                            w.writerow(['add-factor' + (' (' + d['afn'] + ')' if d.get('afn') else '')] + d['af'])
                        w.writerow(['interaction'] + d['int'])
                        w.writerow(['total B - A'] + d['gap'])
                    self._send(f.getvalue(), 'text/csv', name=n.replace('$', '') + '.csv')
                return self._work('Writing ' + n, go)
            if p == '/api/report':
                def go():
                    args = sess.args
                    args.importance = q.get('importance', 'fast') != 'off'
                    args.importance_method = 'exact' if q.get('importance') == 'exact' else 'fast'
                    args.embed = q.get('embed', 'auto')
                    args.focus = [q['focus']] if q.get('focus') else None
                    args.out = os.path.join(sess.dir, 'report.html')
                    build_report(M, args, sess.eqstats)
                    with open(args.out, 'rb') as f:
                        body = f.read()
                    self._send(body, 'text/html', name='scenario_report_%s_vs_%s.html' % (M.B.label, M.A.label))
                return self._work('Building the full report', go)
            self.send_error(404)

        def do_POST(self):
            sess = self._bind()
            u = urlparse(self.path)
            q = {k: v[0] for k, v in parse_qs(u.query).items()}
            p = u.path
            if p == '/api/upload':
                role, name = q.get('role'), os.path.basename(q.get('name', '') or 'file')
                if role not in ROLES:
                    return self._json({'error': 'unknown file kind'})
                d = os.path.join(sess.dir, role)
                os.makedirs(d, exist_ok=True)
                with open(os.path.join(d, name), 'wb') as f:
                    f.write(self._body())
                return self._json({'files': sess.listing()})
            if p == '/api/remove':
                role, name = q.get('role'), os.path.basename(q.get('name', ''))
                if role in ROLES:
                    f = os.path.join(sess.dir, role, name)
                    if name and os.path.isfile(f):
                        os.remove(f)
                    elif not name:
                        shutil.rmtree(os.path.join(sess.dir, role), ignore_errors=True)
                return self._json({'files': sess.listing()})
            try:
                o = json.loads(self._body().decode('utf-8') or '{}')
            except ValueError:
                o = {}
            if p == '/api/load':
                if not sess.files('a') or not sess.files('b'):
                    return self._json({'error': 'Upload scenario A and scenario B first.'})

                def go():
                    sess.opts = o
                    sess.do_check = o.get('check', True) not in (False, '0', 0, 'false')
                    sess.mode = o.get('mode') if o.get('mode') in ('exog', 'keep', 'auto') else sess.mode
                    try:
                        sess.tol = float(o.get('tol') or sess.tol)
                    except ValueError:
                        pass
                    build(sess)
                    self._json(_summary(sess))
                return self._work('Loading and checking the equations', go)
            if not self._need_model():
                return
            M = sess.M
            if p.startswith('/api/check/'):
                act = p[len('/api/check/'):]
                if act == 'test':
                    return self._work('Testing the equation', lambda: self._json(
                        _test_text(sess, o.get('n', '').strip().upper(), o.get('text', ''))))
                if act == 'settings':
                    if o.get('mode') in ('exog', 'keep', 'auto'):
                        sess.mode = o['mode']
                    try:
                        sess.tol = float(o.get('tol', sess.tol))
                    except (TypeError, ValueError):
                        pass
                    if 'check' in o:
                        sess.do_check = o['check'] not in (False, '0', 0, 'false')
                elif act == 'funcs':
                    if 'funcs' in o:
                        sess.funcs = [ln for ln in str(o.get('funcs', '')).splitlines() if ln.strip()]
                    if 'python' in o:
                        sess.pycode = str(o.get('python') or '')
                elif act == 'edit':
                    n, text = o.get('n', '').strip().upper(), str(o.get('text', '')).strip()
                    if text:
                        e = parse_equation_line(text, 'typed')
                        if e is None or isinstance(e, tuple):
                            return self._json({'error': 'cannot read it as an equation: write it as  LEFT = RIGHT'})
                        sess.edits[e.target] = text
                    else:
                        sess.edits.pop(n, None)
                elif act == 'choice':
                    n, c = o.get('n', '').strip().upper(), o.get('choice', '')
                    if c in ('exog', 'keep'):
                        sess.choice[n] = c
                    else:
                        sess.choice.pop(n, None)
                else:
                    return self.send_error(404)

                def go():
                    build(sess)
                    self._json({'summary': _summary(sess), 'check': _check_payload(sess)})
                return self._work('Re-checking the equations', go)
            if p == '/api/explain':
                return self._work('Explaining', lambda: self._json(explain(
                    M, split_tokens([o.get('drivers', '')]), split_tokens([o.get('results', '')]),
                    o.get('hold', True) not in (False, '0', 0), say=sess.say, method=o.get('method', 'shapley'))))
            if p == '/api/shocks_for':
                return self._work('Finding the shocks', lambda: self._json(
                    {'drivers': _shocks_for(M, split_tokens([o.get('results', '')]))}))
            if p == '/api/slides':
                def go():
                    data = explain(M, split_tokens([o.get('drivers', '')]), split_tokens([o.get('results', '')]),
                                   o.get('hold', True) not in (False, '0', 0), method=o.get('method', 'shapley'))
                    ns = argparse.Namespace(drivers=[o.get('drivers', '')], results=[o.get('results', '')],
                                            no_hold=o.get('hold', True) in (False, '0', 0), argv=[])
                    self._send(render_slides(M, ns, data, static=True), 'text/html', name='why_did_it_move.html')
                return self._work('Writing the slides', go)
            self.send_error(404)

    return H


def main(argv=None):
    p = argparse.ArgumentParser(description='Local app: upload two scenarios and the equations, compare and '
                                            'explain them in your browser.')
    p.add_argument('--port', type=int, default=8770)
    p.add_argument('--no-browser', action='store_true')
    p.add_argument('--host', default='127.0.0.1',
                   help='address to serve on; 0.0.0.0 lets other computers use it (each browser gets its own session)')
    p.add_argument('--allow-python', action='store_true',
                   help='with --host: allow Python functions typed in the page (they run on this computer)')
    args = p.parse_args(argv)
    shared = args.host not in ('127.0.0.1', 'localhost', '::1')
    ALLOW_PYTHON[0] = (not shared) or args.allow_python
    here = os.path.dirname(os.path.abspath(__file__))
    with open(os.path.join(here, 'page.html'), encoding='utf-8') as f:
        page = f.read()
    srv = ThreadingHTTPServer((args.host, args.port), make_handler(None, page, multi=True))
    url = 'http://%s:%d/' % ('127.0.0.1' if not shared else args.host, args.port)
    print('Scenario app: %s   (Ctrl+C to stop; each browser has its own session, its files kept in a temporary '
          'folder until it is idle for 3 hours or the app stops)' % url, file=sys.stderr)
    if shared:
        print('Served to other computers: anyone who can reach this address can use it. Python functions are %s.'
              % ('ALLOWED (they run on this computer)' if ALLOW_PYTHON[0] else 'off (--allow-python to allow)'),
              file=sys.stderr)
    if not args.no_browser:
        try:
            import webbrowser
            webbrowser.open(url)
        except Exception:
            pass
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        for s_, _ in SESSIONS.values():
            shutil.rmtree(s_.dir, ignore_errors=True)
    return 0
