"""Checks that the numbers stay the same: run both tools on the demos and test the key results.
Run: python -m unittest discover -s tests"""
import csv
import os
import subprocess
import sys
import tempfile
import unittest
from collections import defaultdict

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
MACRO = os.path.join(ROOT, 'demos', 'macro')
BANK = os.path.join(ROOT, 'demos', 'bank')
DM = ['--a', os.path.join(MACRO, 'baseline.csv'), '--b', os.path.join(MACRO, 'alt_scenario.xlsx'),
      '--eq', os.path.join(MACRO, 'equations.txt')]
DB = ['--a', os.path.join(BANK, 'base.csv'), '--b', os.path.join(BANK, 'stress.csv'),
      '--eq-a', os.path.join(BANK, 'equations_base.txt'), '--eq-b', os.path.join(BANK, 'equations_stress.txt')]


def run(tool, *args):
    r = subprocess.run([sys.executable, os.path.join(ROOT, tool)] + list(args), capture_output=True, text=True,
                       cwd=ROOT)
    if r.returncode != 0:
        raise AssertionError('%s failed:\n%s' % (' '.join(args[:2]), r.stderr[-2000:]))
    return r.stdout + r.stderr


def model(args):
    import argparse
    from engine.build import build_model
    ns = dict(a=None, b=None, eq=None, eq_a=None, eq_b=None, name_a=None, name_b=None, sheet=None, meta=None,
              start=None, end=None, exog=None, af_suffix='_A', geo_sep='auto', tol=1e-6, quiet=True, target=None,
              target_exog=False, area=None, adj_threshold=0.25, map_geo=False, map_boxes=40)
    it = iter(args)
    for k in it:
        key = k.lstrip('-').replace('-', '_')
        ns[key] = [next(it)]
    return build_model(argparse.Namespace(**ns))[0]


class Engine(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.M = model(DM)

    def test_compiled_formulas_match_the_evaluator(self):
        from engine.formulas import compile_expr, evaluate
        M = self.M
        get = M._getter('a')
        n = 0
        for eq in M.eqs.values():
            if not eq.evaluable:
                continue
            for node in (eq.rhs, eq.lhs):
                f = compile_expr(node, M.ppy)
                self.assertIsNotNone(f)
                for t in range(M.ws, M.we + 1):
                    x, y = evaluate(node, get, t, t, M.ppy)[0], f(get, t)
                    self.assertTrue(x == y or (x != x and y != y), (eq.target, t, x, y))
                    n += 1
        self.assertGreater(n, 10000)

    def test_solver_gives_back_scenario_a(self):
        M = self.M
        nodes = [n for n in M.eqs if M.eqs[n].evaluable]
        sim = M.simulate(nodes)
        worst = max(abs(sim[n][t] - M.series(n, 'a')[t]) / (1 + abs(M.series(n, 'a')[t]))
                    for n in nodes for t in range(M.ws, M.we + 1) if sim[n][t] == sim[n][t])
        self.assertLess(worst, 1e-9)

    def test_attribution_of_us_gdp(self):
        res, joint, gap = self.M.attribute('FGDP$.IUSA')
        by = {s: v[-1] for k, s, v in res}
        self.assertAlmostEqual(gap[-1], -296.561, places=2)
        self.assertAlmostEqual(by['FC$.IUSA'], -292.83, places=1)     # the consumption add-factor
        self.assertAlmostEqual(by['FOIL'], -3.70, places=1)


class ScenarioCompare(unittest.TestCase):
    def test_terminal_commands(self):
        out = run('scenario_compare.py', 'attribute', 'FGDP$.IUSA', *DM)
        self.assertIn('99% -292.8', out)
        out = run('scenario_compare.py', 'explain', 'FGDP$.IUSA', *DM)
        self.assertIn('FGDP$.IUSA', out)
        out = run('scenario_compare.py', 'attribute', 'CET1', *DB)
        self.assertIn('equation dropped in B: OPEX', out)

    def test_reports_are_written(self):
        with tempfile.TemporaryDirectory() as d:
            for name, args in (('macro', DM), ('bank', DB)):
                p = os.path.join(d, name + '.html')
                run('scenario_compare.py', 'report', *args, '-o', p, '--quiet')
                html = open(p, encoding='utf-8').read()
                self.assertGreater(len(html), 100000)
                self.assertIn('const D=', html)


class ImpactExplain(unittest.TestCase):
    def test_contributions_add_up(self):
        with tempfile.TemporaryDirectory() as d:
            c = os.path.join(d, 'c.csv')
            run('impact_explain.py', 'report', *DM, '--drivers', 'FOIL, FRFED, FC$.IUSA_A, FHPI.ICA_A',
                '--results', 'FGDP$.IUSA, FHPI.*', '-o', os.path.join(d, 'p.html'), '--csv', c, '--quiet')
            parts, total = defaultdict(float), {}
            with open(c, newline='') as f:
                rows = list(csv.DictReader(f))
            for r in rows:
                v = float(r['B - A'] or 0)
                if r['part'] == 'total (B - A)':
                    total[(r['result'], r['period'])] = v
                else:
                    parts[(r['result'], r['period'])] += v
                if r['result'] == 'FGDP$.IUSA' and r['period'] == '2030Q4' and r['part'] == 'add-factor on FC$.IUSA':
                    self.assertAlmostEqual(v, -292.83, places=1)
            self.assertGreater(len(total), 500)
            for k, g in total.items():
                self.assertAlmostEqual(parts[k], g, delta=2e-5 * (1 + abs(g)), msg=k)   # the CSV keeps 6 digits


class App(unittest.TestCase):
    def test_upload_load_explain(self):
        import json
        import threading
        import urllib.request
        from http.server import ThreadingHTTPServer
        from app.server import Session, make_handler
        sess = Session()
        srv = ThreadingHTTPServer(('127.0.0.1', 0), make_handler(sess, '<html></html>'))
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        url = 'http://127.0.0.1:%d' % srv.server_address[1]

        def call(path, data=None, raw=False):
            body = data if isinstance(data, bytes) else (json.dumps(data).encode() if data is not None else None)
            with urllib.request.urlopen(urllib.request.Request(url + path, data=body,
                                        method='POST' if body is not None else 'GET')) as r:
                return r.read() if raw else json.loads(r.read())
        try:
            for role, f in (('a', 'baseline.csv'), ('b', 'alt_scenario.xlsx'), ('eq', 'equations.txt')):
                with open(os.path.join(MACRO, f), 'rb') as fh:
                    call('/api/upload?role=%s&name=%s' % (role, f), fh.read())
            s = call('/api/load', {})
            self.assertEqual(s['differ'], 313)
            self.assertEqual(call('/api/shocks')['nshocks'], 4)
            inf = call('/api/influence?x=FRFED')
            self.assertEqual(inf['moved'], 307)
            top = call('/api/top?n=5')
            self.assertEqual(len(top['rows']), 5)
            v = call('/api/var?n=FHPI.IOH')
            self.assertIn('cols', v['dec'])
            d = call('/api/shocks_for', {'results': 'FHPI.IOH'})
            self.assertEqual(sorted(d['drivers']), ['AF:FC$.IUSA', 'FOIL', 'FRFED'])
            r = call('/api/explain', {'drivers': '\n'.join(d['drivers']), 'results': 'FHPI.IOH'})
            c = dict(zip([x['label'] for x in r['drivers']], [c[-1] for c in r['results'][0]['c']]))
            self.assertAlmostEqual(c['add-factor on FC$.IUSA'], -1.389, places=2)
            self.assertIn(b'FHPI.IOH', call('/api/top.csv', raw=True))
        finally:
            srv.shutdown()
            import shutil
            shutil.rmtree(sess.dir, ignore_errors=True)


class EquationCheck(unittest.TestCase):
    """The loan demo: one wrong coefficient (DEPOSITS) and one unknown function (YOY in COMMERCIAL)."""
    LOAN = os.path.join(ROOT, 'demos', 'loan')

    def setUp(self):
        from engine.formulas import define_functions
        define_functions([])

    def tearDown(self):
        from engine.formulas import define_functions
        define_functions([])

    def _model(self):
        return model(['--a', os.path.join(self.LOAN, 'base.csv'), '--b', os.path.join(self.LOAN, 'adverse.csv'),
                      '--eq', os.path.join(self.LOAN, 'equations.txt')])

    def test_finds_the_wrong_equation_and_the_unknown_function(self):
        from engine.check import check_model
        c = check_model(self._model())
        st = {r['n']: r['status'] for r in c['rows']}
        self.assertEqual(st['DEPOSITS'], 'mismatch')
        self.assertEqual(st['COMMERCIAL'], 'cannot')
        self.assertEqual(c['unknown'], {'YOY': ['COMMERCIAL']})
        self.assertEqual(sum(1 for v in st.values() if v == 'ok'), 5)

    def test_a_defined_function_is_used(self):
        from engine.check import check_model
        from engine.formulas import define_functions
        self.assertEqual(define_functions(['YOY(X) = X / X(-4) - 1']), [])
        st = {r['n']: r['status'] for r in check_model(self._model())['rows']}
        self.assertEqual(st['COMMERCIAL'], 'ok')

    def test_app_treats_the_wrong_one_as_exogenous_and_takes_an_edit(self):
        import shutil
        from app.server import Session, build
        s = Session()
        try:
            for role, f in (('a', 'base.csv'), ('b', 'adverse.csv'), ('eq', 'equations.txt')):
                os.makedirs(os.path.join(s.dir, role), exist_ok=True)
                shutil.copy(os.path.join(self.LOAN, f), os.path.join(s.dir, role))
            build(s)                                     # mode 'auto': most equations fit -> exogenous
            self.assertEqual(s.check['effective'], 'exog')
            self.assertIn('DEPOSITS', s.M.exog)
            s.funcs = ['YOY(X) = X / X(-4) - 1']
            s.edits['DEPOSITS'] = ('DLOG(DEPOSITS) = 0.0005 + 0.25 * DLOG(DEPOSITS(-1)) + 0.30 * DLOG(YD(-1))'
                                   ' + 0.45 * DLOG(MORTGAGE(-1))')
            build(s)
            self.assertEqual(s.check['counts']['ok'], 7)
            self.assertNotIn('DEPOSITS', s.M.exog)
        finally:
            shutil.rmtree(s.dir, ignore_errors=True)

    def test_python_functions(self):
        from engine.check import check_model
        from engine.formulas import define_python
        try:
            for code in ('def yoy(x):\n    return x / x.shift(4) - 1\n',
                         'def YOY(x):\n    return [x[t] / x[t-4] - 1 if t >= 4 else nan for t in range(len(x))]\n'):
                self.assertEqual(define_python(code), (['YOY'], []))
                st = {r['n']: r['status'] for r in check_model(self._model())['rows']}
                self.assertEqual(st['COMMERCIAL'], 'ok')
            names, err = define_python('def YOY(x):\n    return x / x.shift(4) - 1 +\n')
            self.assertEqual(names, [])
            self.assertIn('cannot read', err[0][1])
            define_python('def YOY(x):\n    return x.nope()\n')
            r = {r['n']: r for r in check_model(self._model())['rows']}['COMMERCIAL']
            self.assertEqual(r['status'], 'cannot')
            self.assertIn('your Python function YOY failed', r['why'])
        finally:
            define_python('')

    def test_check_can_be_switched_off(self):
        import shutil
        from app.server import Session, build
        s = Session()
        try:
            for role, f in (('a', 'base.csv'), ('b', 'adverse.csv'), ('eq', 'equations.txt')):
                os.makedirs(os.path.join(s.dir, role), exist_ok=True)
                shutil.copy(os.path.join(self.LOAN, f), os.path.join(s.dir, role))
            s.do_check = False
            M = build(s)
            self.assertTrue(s.check['skipped'])
            self.assertEqual(s.check['unknown'], {'YOY': ['COMMERCIAL']})
            self.assertFalse(M.eqs['COMMERCIAL'].evaluable)       # set aside, so the solver does not trip on it
            self.assertNotIn('DEPOSITS', M.exog)                  # nothing else changed
        finally:
            shutil.rmtree(s.dir, ignore_errors=True)


if __name__ == '__main__':
    unittest.main()
