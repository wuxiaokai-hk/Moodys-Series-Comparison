#!/usr/bin/env python3
"""impact_explain: why did these results move?

You give two lists:
  drivers  the variables whose contribution you want (assumptions, add-factors, or any variable in the model)
  results  the variables to explain

For every result you get one slide: a chart of B - A over the window, split into the contribution of each
driver, "others" (everything not in your list) and, if it matters, "interaction".

How a driver's contribution is measured (exact, by re-solving the equations):
  base     the model solved with everything at scenario A
  driver   the same, but this driver set to its scenario-B path (an add-factor: its B value), and the
           other listed drivers held at their A path, so a chain (oil -> GDP -> house prices) is not
           counted twice: what goes through GDP is GDP's, oil keeps only what goes around it
  joint    every listed driver at B together
  others      = (B - A) - joint        everything that does not come through your drivers
  interaction = joint - sum of drivers   non-linearity, drivers moving together
Use --no-hold (or untick the box in the page) to let the other drivers respond instead: then each
driver's number is its full effect, and the effects along a chain overlap.

Usage
  python3 impact_explain.py serve --a base.csv --b alt.xlsx --eq equations/      # page with both tabs
  python3 impact_explain.py report --a ... --b ... --eq ... \\
        --drivers "FOIL, FRFED, FC$.IUSA_A" --results "FGDP$.IUSA, FHPI.*" -o why.html

Driver and result lists: names, comma or new-line separated, wildcards (FHPI.*), a geography code
(ICAN = every *.ICAN), a file with names. An add-factor driver: its series name (FC$.IUSA_A) or AF:FC$.IUSA.
Standard library only. Data loading, equations and solver come from scenario_compare.py (same folder).
"""
import argparse
import fnmatch
import json
import os
import re
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
try:
    import scenario_compare as sc
except ImportError:  # the Series-comparison copy has another name
    import scenario_explain as sc


# ---------------------------------------------------------------- lists
def split_tokens(items):
    """Names from strings or files: comma, semicolon, space or new-line separated; '#' starts a comment."""
    out = []
    for it in items or ():
        if isinstance(it, str) and os.path.isfile(it):
            with open(it, 'r', encoding='utf-8-sig', errors='replace') as f:
                it = f.read()
        for line in str(it).splitlines():
            line = line.split('#', 1)[0]
            for tok in re.split(r'[\s,;]+', line):
                tok = tok.strip().strip('"\'').upper()
                if tok:
                    out.append(tok)
    return out


def all_names(M):
    return set(M.a) | set(M.b) | set(M.eqs) | set(M.exog)


def expand(M, tokens, skip_af=False):
    """Tokens -> names, in the order typed. Returns (names, unmatched tokens).
    skip_af: wildcards and geography codes leave out add-factor series (FHPI.* gives no FHPI.ICA_A slide)."""
    names = all_names(M)
    out, seen, miss = [], set(), []
    for tok in tokens:
        if tok.startswith('AF:'):
            hit = [tok] if tok[3:] in names else []
        elif any(c in tok for c in '*?['):
            hit = sorted(n for n in names if fnmatch.fnmatchcase(n, tok))
        elif tok in names:
            hit = [tok]
        else:
            code = tok.lstrip('._')
            hit = sorted(n for n in names if n.endswith('.' + code) or n.endswith('_' + code))
        if skip_af and len(hit) > 1 or skip_af and hit and hit[0] != tok:
            hit = [n for n in hit if M._base_name(n) == n]
        if not hit:
            miss.append(tok)
        for n in hit:
            if n not in seen:
                seen.add(n)
                out.append(n)
    return out, miss


def _ev(M, n):
    return n in M.eqs and M.eqs[n].evaluable


def driver_kind(M, x):
    """('af', base) for an add-factor, ('var', x) for a variable or assumption, None if unusable."""
    if x.startswith('AF:'):
        b = x[3:]
        return ('af', b) if _ev(M, b) else None
    if _ev(M, x):
        return ('var', x)
    b = M._base_name(x)
    if b != x and _ev(M, b):
        return ('af', b)
    sep = M.geo_sep
    for suf in getattr(M, 'af_suffixes', ()) or ('_A',):
        if sep and sep in x:                      # STEM_A.GEO -> STEM.GEO
            st, g = x.rsplit(sep, 1)
            if st.endswith(suf) and _ev(M, st[:-len(suf)] + sep + g):
                return ('af', st[:-len(suf)] + sep + g)
    if x in M.a or x in M.b:
        return ('var', x)
    return None


# ---------------------------------------------------------------- the calculation
def _num(v, sig=6):
    return sc._r(v, sig)


def explain(M, driver_tokens, result_tokens, hold=True, say=lambda m: None):
    t0 = time.time()
    drivers, dmiss = expand(M, driver_tokens)
    results, rmiss = expand(M, result_tokens, skip_af=True)
    notes = []
    if dmiss:
        notes.append('Drivers not found: ' + ', '.join(dmiss))
    if rmiss:
        notes.append('Results not found: ' + ', '.join(rmiss))
    D = []
    for x in drivers:
        k = driver_kind(M, x)
        if k is None:
            notes.append('%s: has no data and no equation that can be solved; left out' % x)
            continue
        kind, base = k
        if kind == 'af':
            changed = bool(M.resid_changed(base))
            label = 'add-factor on ' + base
        else:
            sa, sb = M.series(base, 'a'), M.series(base, 'b')
            changed = sa is not None and sb is not None and any(
                p == p and q == q and abs(q - p) > M.tol * max(1.0, abs(p)) for p, q in
                zip(sa[M.ws:M.we + 1], sb[M.ws:M.we + 1]))
            label = base
        D.append({'id': x, 'kind': kind, 'base': base, 'label': label, 'changed': changed,
                  'desc': M.desc.get(base, '')})
    # the same variable twice (FC$.IUSA and its add-factor are different drivers; FC$.IUSA_A and AF:FC$.IUSA are not)
    uniq, seen = [], set()
    for d in D:
        key = (d['kind'], d['base'])
        if key not in seen:
            seen.add(key)
            uniq.append(d)
    D = uniq
    R = []
    for y in results:
        if y.startswith('AF:'):
            continue
        if M.series(y, 'a') is None or M.series(y, 'b') is None:
            notes.append('%s: not in both scenarios; left out' % y)
            continue
        R.append(y)
    if not D or not R:
        return {'error': 'Nothing to explain: %s.' % ('no usable driver' if not D else 'no usable result'),
                'notes': notes}
    rng = range(M.ws, M.we + 1)
    anc = {y: M.ancestors(y) | {y} for y in R}
    ANC = set().union(*anc.values())
    held = {d['base']: M.series(d['base'], 'a') for d in D if d['kind'] == 'var'} if hold else {}

    def reach(b, stop):
        """What driver b can move, towards the results: downstream of b inside ANC, not passing
        through `stop` (drivers held fixed)."""
        seen, q = {b}, [b]
        while q:
            u = q.pop()
            for v in M.children.get(u, ()):
                if v not in seen and v in ANC and v not in stop:
                    seen.add(v)
                    q.append(v)
        return seen

    # only what the drivers can reach needs solving; the rest stays at its scenario-A data
    U = set()
    for d in D:
        U |= reach(d['base'], ())
    nodes = [n for n in U if _ev(M, n)]
    say('Solving %d equations (of %d upstream of the results) for %d result(s) and %d driver(s) ...'
        % (len(nodes), sum(1 for n in ANC if _ev(M, n)), len(R), len(D)))
    # The reference is scenario A itself: with everything at A the equations give back the A data exactly
    # (their add-factors are worked out from it), so there is no need to solve for it.
    base = {}

    def path(sim, y):
        s = sim.get(y)
        if s is None:
            s = base.get(y)
        if s is None:
            s = M.series(y, 'a')
        return s

    by = {y: path(base, y) for y in R}
    contrib = {y: [] for y in R}

    def run(d, free=None):
        """Re-solve with driver d at B; the other drivers held at A (except `free`, a result that is
        itself a driver: on its own slide it must move)."""
        b = d['base']
        ov = {k: v for k, v in held.items() if k != b and k != free}
        sub = reach(b, ov)
        if d['kind'] == 'var':
            ov[b] = M.series(b, 'b')
            return M.simulate([n for n in sub if _ev(M, n) and n not in ov], override=ov)
        return M.simulate([n for n in sub if _ev(M, n) and n not in ov], override=ov, resid_b={b})

    say('  setup: %.1fs' % (time.time() - t0))
    for i, d in enumerate(D):
        b = d['base']
        t1 = time.time()
        try:
            sim = run(d)
        except sc.EvalError as e:
            notes.append('%s: could not be solved (%s)' % (d['label'], e))
            sim = {}
        for y in R:
            if b == y and d['kind'] == 'var':
                contrib[y].append(None)          # a result cannot explain itself
                continue
            s2 = sim
            if y in held and y != b:             # the result is also a driver: here it is free to move
                try:
                    s2 = run(d, free=y)
                except sc.EvalError:
                    s2 = {}
            yy = path(s2, y)
            contrib[y].append([yy[t] - by[y][t] for t in rng])
        say('  %s: %.1fs' % (d['label'], time.time() - t1))
        d['up'] = [y for y in R if (b in anc[y] and b != y) or (d['kind'] == 'af' and b in anc[y])]
    ov = {d['base']: M.series(d['base'], 'b') for d in D if d['kind'] == 'var'}
    rb = {d['base'] for d in D if d['kind'] == 'af'}
    sim = M.simulate([n for n in nodes if n not in ov], override=ov, resid_b=rb)
    out = []
    for y in R:
        a, bb = M.series(y, 'a'), M.series(y, 'b')
        gap = [bb[t] - a[t] for t in rng]
        s2 = sim
        if y in ov:                               # the result is also a driver: all the others at B, it moves
            s2 = M.simulate([n for n in nodes if n not in ov or n == y],
                            override={k: v for k, v in ov.items() if k != y}, resid_b=rb)
        yy = path(s2, y)
        joint = [yy[t] - by[y][t] for t in rng]
        csum = [sum((c[j] if c is not None and c[j] == c[j] else 0.0) for c in contrib[y]) for j in range(len(gap))]
        res = {'name': y, 'desc': M.desc.get(y, ''),
               'a': [_num(a[t]) for t in rng], 'gap': [_num(v) for v in gap],
               'c': [None if c is None else [_num(v) for v in c] for c in contrib[y]],
               'others': [_num(g - j) for g, j in zip(gap, joint)],
               'inter': [_num(j - s) for j, s in zip(joint, csum)],
               'fit': _num(max([abs(by[y][t] - a[t]) / (1.0 + abs(a[t])) for t in rng
                                if by[y][t] == by[y][t] and a[t] == a[t]] or [0.0]), 3)}
        out.append(res)
    return {'periods': [M.labels[t] for t in rng], 'drivers': D, 'results': out, 'notes': notes, 'hold': hold,
            'a': _lab(M.A), 'b': _lab(M.B),
            'seconds': round(time.time() - t0, 2), 'nodes': len(nodes)}


# ---------------------------------------------------------------- page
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
    return PAGE.replace('__TITLE__', sc._esc(title)).replace('__BOOT__', js)


def _lab(S):
    return getattr(S, 'label', None) or getattr(S, 'name', None) or '?'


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


def write_csv(data, path):
    import csv
    with open(path, 'w', newline='', encoding='utf-8') as f:
        w = csv.writer(f)
        w.writerow(['result', 'part', 'period', 'B - A', '% of A'])
        for r in data['results']:
            parts = [(d['label'], c) for d, c in zip(data['drivers'], r['c']) if c is not None]
            parts += [('others', r['others']), ('interaction', r['inter']), ('total (B - A)', r['gap'])]
            for lab, vals in parts:
                for p, v, a in zip(data['periods'], vals, r['a']):
                    w.writerow([r['name'], lab, p, '' if v is None else v,
                                '' if v is None or not a else _num(v / abs(a) * 100)])


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest='cmd')

    def common(sp):
        sp.add_argument('--a', action='append', required=True, metavar='FILE', help='scenario A data (repeatable)')
        sp.add_argument('--b', action='append', required=True, metavar='FILE', help='scenario B data (repeatable)')
        sp.add_argument('--eq', action='append', metavar='PATH', help='equation file(s) or folder (EViews syntax)')
        sp.add_argument('--eq-a', action='append', metavar='PATH', help='equations of A only, when A and B differ')
        sp.add_argument('--eq-b', action='append', metavar='PATH', help='equations of B only')
        sp.add_argument('--drivers', action='append', metavar='LIST',
                        help='drivers: names, wildcards, a geography code, or a file; repeatable')
        sp.add_argument('--results', action='append', metavar='LIST', help='results to explain (same forms)')
        sp.add_argument('--no-hold', action='store_true',
                        help='let the other listed drivers respond when measuring each one (effects overlap)')
        sp.add_argument('--name-a')
        sp.add_argument('--name-b')
        sp.add_argument('--sheet')
        sp.add_argument('--meta', help='CSV with series name + description')
        sp.add_argument('--start', help='first period (default: where the scenarios first diverge)')
        sp.add_argument('--end', help='last period (default: end of data)')
        sp.add_argument('--exog', action='append', metavar='LIST',
                        help='variables the modeller set although they have an equation (file or comma list)')
        sp.add_argument('--af-suffix', default='_A', help='suffix of add-factor series (default _A)')
        sp.add_argument('--geo-sep', default='auto')
        sp.add_argument('--tol', type=float, default=1e-6)
        sp.add_argument('--quiet', action='store_true')

    sp = sub.add_parser('serve', help='open the page: type drivers and results, get one slide per result')
    common(sp)
    sp.add_argument('--port', type=int, default=8766)
    sp.add_argument('--no-browser', action='store_true')
    sp = sub.add_parser('report', help='write the page for the given lists to one HTML file')
    common(sp)
    sp.add_argument('-o', '--out', default='impact_explain.html')
    sp.add_argument('--csv', help='also write every contribution to this CSV file')
    args = p.parse_args(argv)
    if not args.cmd:
        p.print_help()
        return 1
    args.argv = ['python3', 'impact_explain.py', 'report'] + [a for a in argv[1:]]
    # what scenario_compare's loader expects
    for k, v in dict(target=None, target_exog=False, area=None, adj_threshold=0.25, map_geo=False,
                     map_boxes=40).items():
        setattr(args, k, v)
    if not (args.eq or args.eq_a or args.eq_b):
        raise SystemExit('impact_explain needs the equations (--eq): contributions come from re-solving them')
    M, _, _ = sc.build_model(args)
    if args.cmd == 'serve':
        serve(M, args)
        return 0
    if not (args.drivers and args.results):
        raise SystemExit('report needs --drivers and --results (or use serve to type them in the page)')
    data = explain(M, split_tokens(args.drivers), split_tokens(args.results), not args.no_hold, say=_say(args))
    if data.get('error'):
        raise SystemExit(data['error'] + (' ' + ' '.join(data['notes']) if data.get('notes') else ''))
    for n in data['notes']:
        print('note: ' + n, file=sys.stderr)
    with open(args.out, 'w', encoding='utf-8') as f:
        f.write(render(M, args, data, static=True))
    print('Written %s: %d result(s), %d driver(s), %.1fs' % (args.out, len(data['results']), len(data['drivers']),
                                                           data['seconds']), file=sys.stderr)
    if args.csv:
        write_csv(data, args.csv)
        print('Written %s' % args.csv, file=sys.stderr)
    return 0


PAGE = r'''<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>__TITLE__</title>
<style>
:root{--bg:#fff;--fg:#1d2433;--mut:#667085;--line:#e4e7ec;--card:#f7f8fa;--a:#2563eb;--hl:#fff5d6}
@media (prefers-color-scheme:dark){:root{--bg:#0f1218;--fg:#e6e9ef;--mut:#98a2b3;--line:#2a2f3a;--card:#171b23;--a:#6c9cff;--hl:#3a3216}}
*{box-sizing:border-box}
body{margin:0;font:14px/1.45 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;background:var(--bg);color:var(--fg)}
header{padding:16px 22px 0;border-bottom:1px solid var(--line)}
h1{font-size:19px;margin:0 0 2px}
.mut{color:var(--mut)}.small{font-size:12px}
nav{display:flex;gap:4px;margin-top:12px}
nav button{border:0;background:none;padding:9px 16px;font:inherit;font-weight:600;color:var(--mut);border-bottom:2.5px solid transparent;cursor:pointer}
nav button.on{color:var(--fg);border-bottom-color:var(--a)}
main{padding:18px 22px 40px;max-width:1240px}
.cols{display:grid;grid-template-columns:1fr 1fr;gap:18px}
@media (max-width:800px){.cols{grid-template-columns:1fr}}
textarea{width:100%;height:230px;font:13px/1.5 ui-monospace,SFMono-Regular,Menlo,monospace;padding:10px;border:1px solid var(--line);border-radius:8px;background:var(--bg);color:var(--fg);resize:vertical}
label.h{display:block;font-weight:600;margin-bottom:2px}
.hint{color:var(--mut);font-size:12.5px;margin:2px 0 8px}
.btn{border:1px solid var(--line);background:var(--card);color:var(--fg);border-radius:7px;padding:6px 12px;font:inherit;cursor:pointer}
.btn.pri{background:var(--a);border-color:var(--a);color:#fff;font-weight:600;padding:8px 18px}
.btn:disabled{opacity:.5;cursor:default}
.card{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:12px 14px;margin:12px 0}
.chip{display:inline-block;border:1px solid var(--line);border-radius:12px;padding:1px 9px;margin:2px 4px 2px 0;font-size:12.5px;background:var(--bg)}
.chip i{display:inline-block;width:9px;height:9px;border-radius:2px;margin-right:5px;vertical-align:0}
.bar{display:flex;align-items:center;gap:8px;flex-wrap:wrap;margin-bottom:10px}
select,input[type=text]{font:inherit;padding:5px 8px;border:1px solid var(--line);border-radius:7px;background:var(--bg);color:var(--fg)}
.slide h2{font-size:18px;margin:6px 0 2px}
.lead{margin:6px 0 10px;line-height:1.6}
table{border-collapse:collapse;width:100%;font-size:13px}
th,td{padding:5px 8px;border-bottom:1px solid var(--line);text-align:left}
th{color:var(--mut);font-weight:600;font-size:12px}
td.n,th.n{text-align:right;font-variant-numeric:tabular-nums}
tr.dim td{color:var(--mut)}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(380px,1fr));gap:14px}
.grid .slide{border:1px solid var(--line);border-radius:10px;padding:10px 12px;cursor:pointer}
.grid .slide:hover{border-color:var(--a)}
.dots{display:flex;gap:5px;flex-wrap:wrap;margin:8px 0 2px}
.dots span{width:9px;height:9px;border-radius:50%;background:var(--line);cursor:pointer}
.dots span.on{background:var(--a)}
#tip{position:fixed;pointer-events:none;background:var(--bg);border:1px solid var(--line);border-radius:8px;padding:8px 10px;font-size:12.5px;box-shadow:0 4px 18px rgba(0,0,0,.15);display:none;z-index:9;min-width:220px}
#tip td{padding:1px 6px;border:0}
.warn{color:#b54708}
pre.cmd{white-space:pre-wrap;word-break:break-all;background:var(--card);border:1px solid var(--line);border-radius:8px;padding:10px;font-size:12px}
</style></head><body>
<header><h1>__TITLE__</h1><div class="mut small" id="sub"></div>
<nav><button data-t="in" class="on">1 · Variables</button><button data-t="out">2 · Contributions</button></nav></header>
<main>
<section id="t-in">
 <div class="cols">
  <div><label class="h" for="drv">Drivers</label><div class="hint">The variables whose contribution you want: assumptions, add-factors, or any variable in the model. One per line or comma-separated. Wildcards (<code>FHPI.*</code>), a geography code (<code>ICAN</code>), an add-factor as its series (<code>FC$.IUSA_A</code>) or <code>AF:FC$.IUSA</code>.</div><textarea id="drv" spellcheck="false" placeholder="FOIL&#10;FRFED&#10;FC$.IUSA_A"></textarea></div>
  <div><label class="h" for="res">Results</label><div class="hint">The variables to explain. Each one gets its own slide.</div><textarea id="res" spellcheck="false" placeholder="FGDP$.IUSA&#10;FHPI.*"></textarea></div>
 </div>
 <div style="margin:12px 0"><label><input type="checkbox" id="hold" checked> Hold the other drivers at scenario A when measuring each one</label>
  <div class="hint" style="margin-left:22px">On: a chain is not counted twice. If both oil and GDP are drivers, oil's effect that passes through GDP is GDP's; oil keeps the rest. Off: each driver's full effect, which overlap along a chain.</div></div>
 <div class="bar"><button class="btn pri" id="go">Explain →</button><span id="st" class="mut"></span></div>
 <div id="static"></div>
 <div id="found"></div>
 <div class="card small mut"><b>How a contribution is measured.</b> The equations are re-solved over the window: once with everything at scenario A (base), once per driver with that driver set to its scenario-B path (an add-factor: its B value) and the other drivers held at A, and once with all drivers at B together (joint). A driver's contribution is its run minus the base. <b>Others</b> = (B − A) − joint: everything that does not come through your drivers. <b>Interaction</b> = joint − sum of the drivers: drivers moving together, non-linearity. Shown only when it is not negligible.</div>
</section>
<section id="t-out" hidden>
 <div class="bar">
  <button class="btn" id="prev">◀</button><select id="pick"></select><button class="btn" id="next">▶</button>
  <span class="mut small" id="pos"></span>
  <span style="flex:1"></span>
  <label class="small">show <select id="units"><option value="lvl">B − A (level)</option><option value="pct">% of A</option></select></label>
  <label class="small"><select id="view"><option value="one">one slide at a time</option><option value="all">all results</option></select></label>
  <button class="btn" id="csv">Download CSV</button>
 </div>
 <div class="dots" id="dots"></div>
 <div id="legend" style="margin:6px 0"></div>
 <div id="slides"></div>
 <div id="notes"></div>
</section>
</main>
<div id="tip"></div>
<script>
const BOOT=__BOOT__;
const $=s=>document.querySelector(s),esc=s=>String(s==null?'':s).replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
let DATA=BOOT.data,CUR=0;
const PAL=['#2563eb','#e8590c','#0ca678','#ae3ec9','#f59f00','#1098ad','#d6336c','#5c940d','#7048e8','#c2255c','#495057','#a61e4d'];
const OTH='#adb5bd',INT='#dee2e6';
$('#sub').textContent='Window '+BOOT.window+(BOOT.static?' · saved page (to change the lists, run the command below)':' · local page: type the lists, press Explain');
$('#drv').value=BOOT.drivers;$('#res').value=BOOT.results;$('#hold').checked=BOOT.hold;
document.querySelectorAll('nav button').forEach(b=>b.onclick=()=>tab(b.dataset.t));
function tab(t){document.querySelectorAll('nav button').forEach(b=>b.classList.toggle('on',b.dataset.t===t));$('#t-in').hidden=t!=='in';$('#t-out').hidden=t!=='out';if(t==='out')draw()}
// ---------- tab 1
if(BOOT.static){$('#go').disabled=true;$('#st').textContent='This saved page cannot re-solve the model.';
 $('#static').innerHTML='<div class="card small">To explain other variables, run <code>serve</code> (a local page where you type the lists) or change the lists in this command:<pre class="cmd">'+esc(BOOT.cmd)+'</pre></div>';
 ['#drv','#res','#hold'].forEach(s=>$(s).disabled=true)}
$('#go').onclick=async()=>{const body={drivers:$('#drv').value,results:$('#res').value,hold:$('#hold').checked?'1':'0'};
 $('#go').disabled=true;$('#st').textContent='Re-solving the model …';const t=performance.now();
 try{const r=await fetch('/api/explain',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});const d=await r.json();
  if(d.error){$('#st').innerHTML='<span class="warn">'+esc(d.error)+'</span>';$('#found').innerHTML=notesHtml(d.notes);return}
  DATA=d;CUR=0;$('#st').textContent=`Done in ${((performance.now()-t)/1000).toFixed(1)}s: ${d.results.length} result(s), ${d.drivers.length} driver(s).`;found();tab('out')}
 catch(e){$('#st').innerHTML='<span class="warn">Could not reach the local server ('+esc(e.message)+'). Is impact_explain.py serve still running?</span>'}
 finally{$('#go').disabled=false}};
function notesHtml(n){return n&&n.length?'<div class="card small">'+n.map(x=>'<div class="warn">'+esc(x)+'</div>').join('')+'</div>':''}
function found(){if(!DATA){$('#found').innerHTML='';return}
 $('#found').innerHTML='<div class="card"><b>Drivers</b> '+DATA.drivers.map((d,i)=>`<span class="chip" title="${esc(d.desc)}"><i style="background:${col(i)}"></i>${esc(d.label)}${d.changed?'':' <span class="mut">(same in A and B)</span>'}</span>`).join('')+
  '<br><b>Results</b> '+DATA.results.map(r=>`<span class="chip" title="${esc(r.desc)}">${esc(r.name)}</span>`).join('')+'</div>'+notesHtml(DATA.notes)}
const col=i=>PAL[i%PAL.length];
// ---------- tab 2
const fmt=(v,u)=>{if(v==null||!isFinite(v))return'–';const a=Math.abs(v);const s=u==='pct'?(a>=10?v.toFixed(1):a>=1?v.toFixed(2):v.toFixed(3))+'%':(a>=1e4?v.toLocaleString(undefined,{maximumFractionDigits:0}):a>=100?v.toFixed(1):a>=1?v.toFixed(2):a>=.01?v.toFixed(3):v.toPrecision(2));return (v>0?'+':'')+s.replace('-','−')};
function parts(r,u){const conv=(arr)=>arr.map((v,j)=>v==null?null:(u==='pct'?(r.a[j]?v/Math.abs(r.a[j])*100:null):v));
 const P=[];DATA.drivers.forEach((d,i)=>{if(r.c[i])P.push({label:d.label,color:col(i),v:conv(r.c[i]),up:d.up.includes(r.name),i})});
 P.push({label:'others (not in your list)',color:OTH,v:conv(r.others),other:true});
 const gmax=Math.max(1e-12,...r.gap.map(Math.abs).filter(isFinite)),imax=Math.max(0,...r.inter.map(v=>Math.abs(v||0)));
 if(imax>0.02*gmax)P.push({label:DATA.hold?'interaction':'overlap (counted twice)',color:INT,v:conv(r.inter),inter:true});
 return {P,gap:conv(r.gap)}}
function lastIdx(r){for(let j=r.gap.length-1;j>=0;j--)if(r.gap[j]!=null)return j;return r.gap.length-1}
function chart(r,u,W,H,small){const {P,gap}=parts(r,u),T=DATA.periods.length,ml=small?44:62,mr=10,mt=10,mb=small?22:34,iw=W-ml-mr,ih=H-mt-mb;
 const pos=Array(T).fill(0),neg=Array(T).fill(0),segs=[];
 P.forEach(p=>p.v.forEach((v,j)=>{if(v==null||!isFinite(v)||v===0)return;if(v>0){segs.push([p,j,pos[j],pos[j]+v]);pos[j]+=v}else{segs.push([p,j,neg[j]+v,neg[j]]);neg[j]+=v}}));
 let lo=Math.min(0,...neg,...gap.filter(v=>v!=null&&isFinite(v))),hi=Math.max(0,...pos,...gap.filter(v=>v!=null&&isFinite(v)));if(hi===lo){hi+=1;lo-=1}const pad=(hi-lo)*.06;hi+=pad;lo-=pad;
 const bw=iw/T,X=j=>ml+j*bw,Y=v=>mt+(hi-v)/(hi-lo)*ih;
 const step=Math.pow(10,Math.floor(Math.log10((hi-lo)/4))),nice=[1,2,2.5,5,10].map(k=>k*step).find(s=>(hi-lo)/s<=(small?4:6))||step*10;
 let g='';for(let v=Math.ceil(lo/nice)*nice;v<=hi;v+=nice){const y=Y(v);g+=`<line x1="${ml}" x2="${W-mr}" y1="${y}" y2="${y}" stroke="var(--line)" ${Math.abs(v)<nice/1e6?'stroke-width="1.4" stroke="var(--mut)"':''}/><text x="${ml-6}" y="${y+4}" text-anchor="end" font-size="${small?9.5:11}" fill="var(--mut)">${fmt(Math.abs(v)<nice/1e6?0:v,u).replace('+','')}</text>`}
 const every=Math.max(1,Math.ceil(T/(small?6:14)));DATA.periods.forEach((p,j)=>{if(j%every===0)g+=`<text x="${X(j)+bw/2}" y="${H-mb+(small?14:16)}" text-anchor="middle" font-size="${small?9.5:11}" fill="var(--mut)">${esc(p)}</text>`});
 segs.forEach(([p,j,a,b])=>{g+=`<rect x="${X(j)+bw*.12}" y="${Y(b)}" width="${bw*.76}" height="${Math.max(.5,Y(a)-Y(b))}" fill="${p.color}"${p.inter?' stroke="var(--mut)" stroke-width=".5" stroke-dasharray="2 2"':''}/>`});
 let d='';gap.forEach((v,j)=>{if(v==null||!isFinite(v))return;d+=(d?'L':'M')+(X(j)+bw/2)+','+Y(v)});
 g+=`<path d="${d}" fill="none" stroke="var(--fg)" stroke-width="${small?1.6:2.2}"/>`;
 if(!small)gap.forEach((v,j)=>{if(v!=null&&isFinite(v))g+=`<circle cx="${X(j)+bw/2}" cy="${Y(v)}" r="2.6" fill="var(--fg)"/>`});
 g+=`<rect class="hit" x="${ml}" y="${mt}" width="${iw}" height="${ih}" fill="transparent"/>`;
 return {svg:`<svg width="${W}" height="${H}" viewBox="0 0 ${W} ${H}" style="max-width:100%;height:auto;display:block" data-r="${esc(r.name)}" data-ml="${ml}" data-bw="${bw}">${g}</svg>`,P,gap}}
function lead(r,u){const {P,gap}=parts(r,u),j=lastIdx(r),per=DATA.periods[j];
 const items=P.filter(p=>p.v[j]!=null&&isFinite(p.v[j])).sort((a,b)=>Math.abs(b.v[j])-Math.abs(a.v[j]));
 const tiny=v=>Math.abs(v)<=1e-4*Math.abs(gap[j]||1),near=(v)=>tiny(v)?'≈ 0':fmt(v,u);
 const top=items.filter(p=>!p.other&&!p.inter&&p.up&&!tiny(p.v[j])).slice(0,4);
 let s=`By <b>${esc(per)}</b>, ${esc(r.name)} is <b>${fmt(gap[j],u)}</b>${u==='pct'?'':' (B − A)'} in ${esc(DATA.b)} vs ${esc(DATA.a)}. `;
 if(top.length)s+='Of that, '+top.map(p=>`<span style="color:${p.color};font-weight:600">${esc(p.label)}</span> ${fmt(p.v[j],u)}`).join(', ');
 const o=P.find(p=>p.other);if(o)s+=`${top.length?'; ':''}others ${near(o.v[j])}`;const it=P.find(p=>p.inter);if(it)s+=`; interaction ${fmt(it.v[j],u)}`;s+='.';
 // over the whole window
 const avg=p=>{const v=p.v.filter(x=>x!=null&&isFinite(x));return v.length?v.reduce((a,b)=>a+b,0)/v.length:0};
 const big=P.filter(p=>!p.inter).map(p=>[p,avg(p)]).sort((a,b)=>Math.abs(b[1])-Math.abs(a[1]))[0];
 if(big&&Math.abs(big[1])>0)s+=` Over the whole window the biggest part is ${big[0].other?'from <b>others</b>':`<b style="color:${big[0].color}">${esc(big[0].label)}</b>`} (average ${fmt(big[1],u)}).`;
 const dead=DATA.drivers.filter((d,i)=>!d.up.includes(r.name)&&r.c[i]).map(d=>d.label);if(dead.length)s+=` <span class="mut">Not upstream of ${esc(r.name)}, so 0: ${dead.map(esc).join(', ')}.</span>`;
 if(r.fit>1e-4)s+=` <span class="warn">The equations reproduce scenario A only to ${(r.fit*100).toFixed(2)}% here, so read small numbers with care.</span>`;
 return s}
function table(r,u){const {P,gap}=parts(r,u),j=lastIdx(r);
 const avg=p=>{const v=p.v.filter(x=>x!=null&&isFinite(x));return v.length?v.reduce((a,b)=>a+b,0)/v.length:null};
 const peak=p=>{let b=null,k=-1;p.v.forEach((v,i)=>{if(v!=null&&isFinite(v)&&(b==null||Math.abs(v)>Math.abs(b))){b=v;k=i}});return [b,k]};
 let h=`<table><thead><tr><th>Part</th><th class="n">At ${esc(DATA.periods[j])}</th><th class="n">Share at end</th><th class="n">Average</th><th class="n">Largest (when)</th></tr></thead><tbody>`;
 const tot=gap[j];P.forEach(p=>{const [pk,k]=peak(p),dim=!p.other&&!p.inter&&!p.up;h+=`<tr${dim?' class="dim"':''}><td><span class="chip" style="border:0;padding:0;background:none"><i style="background:${p.color}"></i></span>${esc(p.label)}${dim?' <span class="small">(does not feed it)</span>':''}</td><td class="n">${fmt(p.v[j],u)}</td><td class="n">${tot&&p.v[j]!=null?Math.round(100*p.v[j]/tot)+'%':'–'}</td><td class="n">${fmt(avg(p),u)}</td><td class="n">${fmt(pk,u)}${k>=0?' <span class="mut small">'+esc(DATA.periods[k])+'</span>':''}</td></tr>`});
 h+=`<tr><td><b>Total: B − A</b></td><td class="n"><b>${fmt(tot,u)}</b></td><td class="n">100%</td><td class="n">${fmt(avg({v:gap}),u)}</td><td></td></tr></tbody></table>`;return h}
function legend(){if(!DATA)return'';const it=DATA.drivers.map((d,i)=>`<span class="chip" title="${esc(d.desc)}"><i style="background:${col(i)}"></i>${esc(d.label)}</span>`);
 it.push(`<span class="chip"><i style="background:${OTH}"></i>others (not in your list)</span>`,`<span class="chip"><i style="background:${INT};outline:1px dashed var(--mut)"></i>interaction</span>`,`<span class="chip"><i style="background:var(--fg);height:3px;vertical-align:3px"></i>total B − A</span>`);return it.join('')}
function draw(){if(!DATA){$('#slides').innerHTML='<div class="card">Fill in the lists on the first tab and press <b>Explain</b>.</div>';return}
 const u=$('#units').value,v=$('#view').value,R=DATA.results;CUR=Math.max(0,Math.min(CUR,R.length-1));
 $('#pick').innerHTML=R.map((r,i)=>`<option value="${i}"${i===CUR?' selected':''}>${esc(r.name)}${r.desc?' — '+esc(r.desc.slice(0,50)):''}</option>`).join('');
 $('#pos').textContent=`${CUR+1} of ${R.length}`;$('#legend').innerHTML=legend();$('#notes').innerHTML=notesHtml(DATA.notes);
 $('#dots').innerHTML=R.length>1&&R.length<=80?R.map((r,i)=>`<span class="${i===CUR?'on':''}" data-i="${i}" title="${esc(r.name)}"></span>`).join(''):'';
 ['#prev','#next','#pick','#pos','#dots'].forEach(s=>$(s).style.visibility=v==='one'?'visible':'hidden');
 if(v==='one'){const r=R[CUR],c=chart(r,u,1180,420,false);
  $('#slides').innerHTML=`<div class="slide"><h2>${esc(r.name)}</h2><div class="mut">${esc(r.desc)}</div><div class="lead">${lead(r,u)}</div>${c.svg}<div style="margin-top:12px">${table(r,u)}</div></div>`}
 else $('#slides').innerHTML='<div class="grid">'+R.map((r,i)=>{const c=chart(r,u,420,210,true),j=lastIdx(r);return `<div class="slide" data-i="${i}"><b>${esc(r.name)}</b> <span class="mut small">${fmt(parts(r,u).gap[j],u)} at ${esc(DATA.periods[j])}</span><div class="mut small" style="white-space:nowrap;overflow:hidden;text-overflow:ellipsis">${esc(r.desc)}</div>${c.svg}</div>`}).join('')+'</div>';
 tipWire()}
function tipWire(){const tip=$('#tip'),u=$('#units').value;
 document.querySelectorAll('#slides svg').forEach(sv=>{const r=DATA.results.find(x=>x.name===sv.dataset.r),ml=+sv.dataset.ml,bw=+sv.dataset.bw;
  sv.onmousemove=e=>{const bb=sv.getBoundingClientRect(),sc=bb.width/sv.viewBox.baseVal.width,x=(e.clientX-bb.left)/sc,j=Math.floor((x-ml)/bw);
   if(j<0||j>=DATA.periods.length){tip.style.display='none';return}const {P,gap}=parts(r,u);
   tip.innerHTML=`<b>${esc(r.name)} · ${esc(DATA.periods[j])}</b><table>${P.filter(p=>p.v[j]!=null).sort((a,b)=>Math.abs(b.v[j])-Math.abs(a.v[j])).map(p=>`<tr><td><i style="display:inline-block;width:9px;height:9px;border-radius:2px;background:${p.color}"></i> ${esc(p.label)}</td><td style="text-align:right">${fmt(p.v[j],u)}</td></tr>`).join('')}<tr><td><b>total B − A</b></td><td style="text-align:right"><b>${fmt(gap[j],u)}</b></td></tr></table>`;
   tip.style.display='block';tip.style.left=Math.min(innerWidth-tip.offsetWidth-10,e.clientX+14)+'px';tip.style.top=Math.min(innerHeight-tip.offsetHeight-10,e.clientY+14)+'px'};
  sv.onmouseleave=()=>tip.style.display='none'})}
$('#prev').onclick=()=>{CUR=(CUR-1+DATA.results.length)%DATA.results.length;draw()};
$('#next').onclick=()=>{CUR=(CUR+1)%DATA.results.length;draw()};
$('#pick').onchange=()=>{CUR=+$('#pick').value;draw()};
$('#dots').onclick=e=>{const s=e.target.closest('[data-i]');if(s){CUR=+s.dataset.i;draw()}};
$('#slides').onclick=e=>{const s=e.target.closest('.grid .slide');if(s){CUR=+s.dataset.i;$('#view').value='one';draw();scrollTo(0,0)}};
['#units','#view'].forEach(s=>$(s).onchange=draw);
document.addEventListener('keydown',e=>{if($('#t-out').hidden||!DATA||/INPUT|TEXTAREA|SELECT/.test(document.activeElement.tagName))return;if(e.key==='ArrowRight')$('#next').click();if(e.key==='ArrowLeft')$('#prev').click()});
$('#csv').onclick=()=>{if(!DATA)return;const rows=[['result','part','period','B - A','% of A']];
 DATA.results.forEach(r=>{const ps=DATA.drivers.map((d,i)=>[d.label,r.c[i]]).filter(x=>x[1]);ps.push(['others',r.others],['interaction',r.inter],['total (B - A)',r.gap]);
  ps.forEach(([l,v])=>v.forEach((x,j)=>rows.push([r.name,l,DATA.periods[j],x==null?'':x,x==null||!r.a[j]?'':x/Math.abs(r.a[j])*100])))});
 const csv=rows.map(r=>r.map(c=>/[",\n]/.test(String(c))?'"'+String(c).replace(/"/g,'""')+'"':c).join(',')).join('\n');
 const a=document.createElement('a');a.href=URL.createObjectURL(new Blob([csv],{type:'text/csv'}));a.download='contributions.csv';a.click()};
found();if(DATA)tab('out');
</script></body></html>'''

if __name__ == '__main__':
    sys.exit(main())
