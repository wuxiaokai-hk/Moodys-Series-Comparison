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
from engine.fmt import KIND_TEXT, _r
from compare.commands import _formula_af
from compare.report import build_report
from compare.report_data import _dec_payload
from impact.explain import explain, split_tokens
from impact.page import render as render_slides

ROLES = ('a', 'b', 'eq', 'eqa', 'eqb', 'meta', 'exog')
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


def _summary(sess):
    """What was loaded: quick, nothing is analysed until you choose what to do."""
    M = sess.M
    ne = sum(1 for e in M.eqs.values() if e.evaluable)
    geos = sorted({M.geo(n) for n in M.differs} - {''})
    return {'a': M.A.label, 'b': M.B.label, 'window': [M.labels[M.ws], M.labels[M.we]],
            'series': len(set(M.a) | set(M.b)), 'differ': len(M.differs), 'eqs': len(M.eqs), 'evaluable': ne,
            'has_eqs': bool(M.has_eqs), 'geos': geos,
            'periods': M.labels[max(0, M.ws - CONTEXT):M.we + 1], 'wstart': M.ws - max(0, M.ws - CONTEXT),
            'kinds': KIND_TEXT}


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


def make_handler(sess, page):
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, body, ctype='application/json', name=None, code=200):
            if isinstance(body, str):
                body = body.encode('utf-8')
            self.send_response(code)
            self.send_header('Content-Type', ctype + '; charset=utf-8')
            self.send_header('Content-Length', str(len(body)))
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
            if sess.M is None:
                self._json({'error': 'Load the files first (tab 1).'})
                return False
            return True

        def _work(self, what, fn):
            """Run a long job under the lock, with its progress shown in the page."""
            if not sess.lock.acquire(blocking=False):
                return self._json({'error': 'Still working on: %s. Wait for it to finish.' % sess.busy})
            sess.busy, sess.log = what, []
            old = sys.stderr
            sys.stderr = _Tee(sess, old)
            t0 = time.time()
            try:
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
                sess.lock.release()

        def do_GET(self):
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
                    args = _model_args(sess, o)
                    M, eqstats, fails = build_model(args)
                    sess.M, sess.eqstats, sess.args = M, eqstats, args
                    sess.args.key_list = load_exog(args.key) if args.key else None
                    self._json(_summary(sess))
                return self._work('Loading the files', go)
            if not self._need_model():
                return
            M = sess.M
            if p == '/api/explain':
                return self._work('Explaining', lambda: self._json(explain(
                    M, split_tokens([o.get('drivers', '')]), split_tokens([o.get('results', '')]),
                    o.get('hold', True) not in (False, '0', 0), say=sess.say)))
            if p == '/api/shocks_for':
                return self._work('Finding the shocks', lambda: self._json(
                    {'drivers': _shocks_for(M, split_tokens([o.get('results', '')]))}))
            if p == '/api/slides':
                def go():
                    data = explain(M, split_tokens([o.get('drivers', '')]), split_tokens([o.get('results', '')]),
                                   o.get('hold', True) not in (False, '0', 0))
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
    args = p.parse_args(argv)
    here = os.path.dirname(os.path.abspath(__file__))
    with open(os.path.join(here, 'page.html'), encoding='utf-8') as f:
        page = f.read()
    sess = Session()
    srv = ThreadingHTTPServer(('127.0.0.1', args.port), make_handler(sess, page))
    url = 'http://127.0.0.1:%d/' % args.port
    print('Scenario app: %s   (Ctrl+C to stop; uploaded files are kept in %s until then)' % (url, sess.dir),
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
        shutil.rmtree(sess.dir, ignore_errors=True)
    return 0
