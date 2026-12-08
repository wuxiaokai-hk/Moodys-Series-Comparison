"""The page (page.html): writing it to a file, or serving it locally so the lists can be changed."""
import json
import os
import re
import sys

from engine.fmt import _esc
from impact.explain import _lab, all_names, explain, split_tokens


def render(M, args, data=None, static=False):
    names = sorted(all_names(M))
    boot = {'static': static, 'data': data,
            'drivers': '\n'.join(split_tokens(args.drivers)) if args.drivers else '',
            'results': '\n'.join(split_tokens(args.results)) if args.results else '',
            'hold': not args.no_hold, 'names': names,
            'window': '%s – %s' % (M.labels[M.ws], M.labels[M.we]),
            'cmd': ' '.join(_shell(a) for a in (getattr(args, 'argv', None) or []))}
    title = 'Why did it move? %s vs %s' % (_lab(M.B), _lab(M.A))
    js = json.dumps(boot, allow_nan=False, default=str).replace('</', '<\\/')
    return PAGE.replace('__TITLE__', _esc(title)).replace('__BOOT__', js)


def _shell(a):
    return a if re.fullmatch(r'[\w./:=@%+,-]+', a) else "'" + a.replace("'", "'\\''") + "'"


def serve(M, args):
    from http.server import HTTPServer, BaseHTTPRequestHandler
    from urllib.parse import urlparse, parse_qs
    import webbrowser
    data = None
    if args.drivers and args.results:
        data = explain(M, split_tokens(args.drivers), split_tokens(args.results), not args.no_hold, say=_say(args))
    page = render(M, args, data).encode('utf-8')

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, body, ctype='application/json'):
            self.send_response(200)
            self.send_header('Content-Type', ctype + '; charset=utf-8')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _api(self, q):
            try:
                out = explain(M, split_tokens([q.get('drivers', '')]), split_tokens([q.get('results', '')]),
                              q.get('hold', '1') != '0', say=_say(args))
            except Exception as e:  # keep the server alive
                out = {'error': '%s: %s' % (type(e).__name__, e)}
            self._send(json.dumps(out, allow_nan=False, default=str).encode('utf-8'))

        def do_GET(self):
            u = urlparse(self.path)
            if u.path in ('/', '/index.html'):
                return self._send(page, 'text/html')
            if u.path == '/api/explain':
                return self._api({k: v[0] for k, v in parse_qs(u.query).items()})
            self.send_error(404)

        def do_POST(self):
            if urlparse(self.path).path != '/api/explain':
                return self.send_error(404)
            n = int(self.headers.get('Content-Length') or 0)
            try:
                q = json.loads(self.rfile.read(n).decode('utf-8') or '{}')
            except ValueError:
                q = {}
            self._api({k: str(v) for k, v in q.items()})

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


def _say(args):
    return (lambda m: None) if getattr(args, 'quiet', False) else (lambda m: print(m, file=sys.stderr))


# the page itself is in page.html, next to this file


with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'page.html'),
          encoding='utf-8', newline='') as _f:
    PAGE = _f.read()
