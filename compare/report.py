"""Writing the HTML report (template in report.html) and the local server (serve)."""
import json
import os
import sys

from engine.model import parse_shock
from engine.fmt import _esc, _r
from engine.build import _norm
from compare.report_data import _dec_payload, _vals_payload, build_data, write_check


def render_html(M, data):
    js = json.dumps(data, separators=(',', ':'), allow_nan=False).replace('</', '<\\/')
    return HTML_TEMPLATE.replace('__TITLE__', _esc('%s vs %s' % (M.A.label, M.B.label))).replace('__DATA__', js)


def build_report(M, args, eqstats):
    if M.has_eqs:
        write_check(M, os.path.splitext(args.out)[0] + '_not_evaluable.csv', quiet=not M.verbose)
    data, _ = build_data(M, args, eqstats)
    out = render_html(M, data)
    with open(args.out, 'w', encoding='utf-8') as f:
        f.write(out)
    if M.verbose:
        print('Report written: %s (%.1f MB)' % (args.out, os.path.getsize(args.out) / 1e6), file=sys.stderr)


def _impact_payload(M, x, y, shock_s):
    shock = parse_shock(shock_s)
    if y and y != x and y not in M.descendants(x):
        return {'none': True}
    eff, info = M.impact(x, y or None, shock)
    rng = range(M.ws, M.we + 1)
    out = {'per': [M.labels[t] for t in rng], 'nodes': info['nodes'], 'blocked': info['blocked'][:20],
           'shock': shock_s or ''}
    if y:
        A, Bv = M.series(y, 'a'), M.series(y, 'b')
        out['y'] = [_r(v) for v in eff.get(y, [])]
        out['gap'] = [_r(Bv[t] - A[t]) for t in rng]
        out['ya'] = [_r(A[t]) for t in rng]
    top = []
    for n, e in eff.items():
        if n == x or n == y:
            continue
        a = M.series(n, 'a')
        pc = [(v / abs(a[t]) * 100) if (v == v and a[t] == a[t] and a[t]) else None for v, t in zip(e, rng)]
        m = max([abs(p) for p in pc if p is not None] + [0])
        if m > 0:
            top.append((m, n, e, pc))
    top.sort(key=lambda z: -z[0])
    out['top'] = [[n, [_r(v) for v in e], [_r(p, 4) for p in pc]] for _, n, e, pc in top[:60]]
    return out


def _attr_payload(M, y):
    res, joint, gap = M.attribute(y)
    i = max(j for j, g in enumerate(gap) if g == g)
    rows = [[s, kind, M.af.get(s) if kind == 'addfactor' else None, [_r(v, 5) for v in e]]
            for kind, s, e in sorted(res, key=lambda r: -abs(r[2][i]) if r[2][i] == r[2][i] else 0)
            if abs(e[i]) > 1e-9 * max(1.0, abs(gap[i]))]
    return {'per': [M.labels[t] for t in range(M.ws, M.we + 1)], 'iend': i, 'gap': [_r(v) for v in gap],
            'joint': [_r(v) for v in joint], 'rows': rows[:60]}


def cmd_serve(M, args, eqstats):
    from http.server import HTTPServer, BaseHTTPRequestHandler
    from urllib.parse import urlparse, parse_qs
    import webbrowser
    data, es = build_data(M, args, eqstats, serve=True)
    page = render_html(M, data).encode('utf-8')

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, body, ctype='application/json'):
            self.send_response(200)
            self.send_header('Content-Type', ctype + '; charset=utf-8')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            u = urlparse(self.path)
            q = {k: v[0] for k, v in parse_qs(u.query).items()}
            try:
                if u.path in ('/', '/index.html'):
                    return self._send(page, 'text/html')
                if u.path == '/api/detail':
                    n = _norm(M, q['n'])
                    out = {'n': n, 'vals': _vals_payload(M, n, es), 'dec': _dec_payload(M, n),
                           'eqt': M.eqs[n].text[:700] if n in M.eqs else (M.exog[n].text[:700] if n in M.exog else None),
                           'why': M.eqs[n].why if n in M.eqs else None, 'desc': M.desc.get(n, '')}
                elif u.path == '/api/impact':
                    out = _impact_payload(M, _norm(M, q['x']), _norm(M, q['y']) if q.get('y') else None,
                                          q.get('shock'))
                elif u.path == '/api/influence':
                    r = M.influence(_norm(M, q['x']), parse_shock(q.get('shock')))
                    r['top'] = [[n, _r(v), _r(p, 4), lab] for n, v, p, lab in r['top']]
                    out = r
                elif u.path == '/api/attr':
                    out = _attr_payload(M, _norm(M, q['y']))
                else:
                    self.send_error(404)
                    return
            except SystemExit as e:
                out = {'error': str(e)}
            except Exception as e:  # keep the server alive
                out = {'error': '%s: %s' % (type(e).__name__, e)}
            self._send(json.dumps(out, allow_nan=False, default=str).encode('utf-8'))

    srv = HTTPServer(('127.0.0.1', args.port), H)
    url = 'http://127.0.0.1:%d/' % args.port
    print('Serving %s  (Ctrl+C to stop)' % url, file=sys.stderr)
    if not args.no_browser:
        try:
            webbrowser.open(url)
        except Exception:
            pass
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


# the page itself is in report.html, next to this file


with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'report.html'),
          encoding='utf-8', newline='') as _f:
    HTML_TEMPLATE = _f.read()
