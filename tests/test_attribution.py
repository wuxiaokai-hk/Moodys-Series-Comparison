"""Shares of the difference B - A: hand-checked numbers, many drivers, holes, and a short random run."""
import os
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, 'tests'))

from test_tools import model  # noqa: E402

Q = ['2026Q1', '2026Q2', '2026Q3', '2026Q4', '2027Q1', '2027Q2', '2027Q3', '2027Q4']


def write(d, name, text):
    p = os.path.join(d, name)
    with open(p, 'w', encoding='utf-8') as f:
        f.write(text)
    return p


def table(cols, rows):
    return ','.join(['date'] + cols) + '\n' + ''.join(
        ','.join([q] + ['' if v is None else repr(float(v)) for v in r]) + '\n' for q, r in zip(Q, rows))


def hand_model(d):
    """Y1 = 2*X1 + 3*X2, Y2 = X1*X2, Y3 = X3, Y4 = X1 + X2 in A and X1 + 2*X2 in B, Y5 data only.
    A: X1 = 10, X2 = 5 throughout. B: X1 and X2 grow from 2026Q3; at the end dX1 = 7, dX2 = 3."""
    x1b = [10, 10, 12, 13, 14, 15, 16, 17]
    x2b = [5, 5, 6, 6, 7, 7, 8, 8]
    cols = ['X1', 'X2', 'X3', 'Y1', 'Y2', 'Y3', 'Y4', 'Y5']
    ra = [[10, 5, 2, 35, 50, 2, 15, 11]] * 8
    rb = [[a, b, 2, 2 * a + 3 * b, a * b, 2, a + 2 * b, 11 + i] for i, (a, b) in enumerate(zip(x1b, x2b))]
    return ['--a', write(d, 'a.csv', table(cols, ra)), '--b', write(d, 'b.csv', table(cols, rb)),
            '--eq-a', write(d, 'eq_a.txt', 'Y1 = 2*X1 + 3*X2\nY2 = X1*X2\nY3 = X3\nY4 = X1 + X2\n'),
            '--eq-b', write(d, 'eq_b.txt', 'Y1 = 2*X1 + 3*X2\nY2 = X1*X2\nY3 = X3\nY4 = X1 + 2*X2\n')]


class Shares(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from impact.explain import explain
        cls.dir = tempfile.TemporaryDirectory()
        cls.M = model(hand_model(cls.dir.name))
        cls.fair = explain(cls.M, ['X1', 'X2', 'EQ:Y4'], ['Y1', 'Y2', 'Y3', 'Y4', 'Y5'], True)
        cls.one = explain(cls.M, ['X1', 'X2', 'EQ:Y4'], ['Y1', 'Y2', 'Y3', 'Y4', 'Y5'], True, method='one')

    @classmethod
    def tearDownClass(cls):
        cls.dir.cleanup()

    def res(self, out, y):
        return next(r for r in out['results'] if r['name'] == y)

    def test_linear(self):
        for out in (self.fair, self.one):
            r = self.res(out, 'Y1')
            self.assertAlmostEqual(r['c'][0][-1], 14)
            self.assertAlmostEqual(r['c'][1][-1], 9)
            self.assertAlmostEqual(r['share']['c'][0][-1], 14 / 23, places=6)
            self.assertAlmostEqual(r['share']['c'][1][-1], 9 / 23, places=6)

    def test_product_fair_split(self):
        r = self.res(self.fair, 'Y2')                 # 17*8 - 50 = 86 = 45.5 + 40.5
        self.assertAlmostEqual(r['c'][0][-1], 45.5)
        self.assertAlmostEqual(r['c'][1][-1], 40.5)
        self.assertAlmostEqual(r['inter'][-1], 0)
        r = self.res(self.one, 'Y2')                  # alone: 35 and 30, the rest (21) is interaction
        self.assertAlmostEqual(r['c'][0][-1], 35)
        self.assertAlmostEqual(r['c'][1][-1], 30)
        self.assertAlmostEqual(r['inter'][-1], 21)
        self.assertAlmostEqual(r['share']['inter'][-1], 21 / 86, places=6)

    def test_equation_change(self):
        r = self.res(self.fair, 'Y4')                 # 17 + 16 - 15 = 18 = 7 + 4.5 + 6.5
        self.assertEqual([round(c[-1], 6) for c in r['c']], [7, 4.5, 6.5])
        self.assertIn('equation of Y4', self.fair['drivers'][2]['label'])
        self.assertAlmostEqual(sum(s[-1] for s in r['share']['c']) + r['share']['others'][-1], 1, places=6)

    def test_no_difference_and_no_equation(self):
        r = self.res(self.fair, 'Y3')
        self.assertTrue(all(s is None for s in r['share']['others']))
        r = self.res(self.fair, 'Y5')
        self.assertTrue(r['noeq'])
        self.assertAlmostEqual(r['share']['others'][-1], 1)

    def test_window_share(self):
        r = self.res(self.fair, 'Y1')
        self.assertTrue(r['one_sign'])
        w = r['share_window']
        self.assertAlmostEqual(w['c'][0] + w['c'][1] + w['others'], 1, places=6)

    def test_csv(self):
        from impact.explain import write_csv
        p = os.path.join(self.dir.name, 'c.csv')
        write_csv(self.fair, p)
        with open(p, encoding='utf-8') as f:
            text = f.read()
        self.assertIn('share of the difference (%)', text)
        self.assertIn('whole window', text)


class ManyDriversAndHoles(unittest.TestCase):
    def test_sampled_split_adds_up(self):
        """Ten drivers: the fair split is sampled, but the parts still add up exactly."""
        from impact.explain import explain
        n = 10
        cols = ['X%d' % i for i in range(n)] + ['Y']
        xa = [1.0 + i for i in range(n)]
        ra, rb = [], []
        for t in range(8):
            xb = [x * (1 + 0.05 * t * ((i % 3) - 1)) for i, x in enumerate(xa)]
            f = lambda x: sum(x) + x[0] * x[1] + x[2] * x[3] * 0.1      # noqa: E731
            ra.append(xa + [f(xa)])
            rb.append(xb + [f(xb)])
        with tempfile.TemporaryDirectory() as d:
            M = model(['--a', write(d, 'a.csv', table(cols, ra)), '--b', write(d, 'b.csv', table(cols, rb)),
                       '--eq', write(d, 'eq.txt', 'Y = ' + ' + '.join(cols[:-1]) + ' + X0*X1 + X2*X3*0.1\n')])
            out = explain(M, cols[:-1], ['Y'], True)
        self.assertTrue(out['sampled'])
        r = out['results'][0]
        for t, g in enumerate(r['gap']):
            tot = sum(c[t] for c in r['c']) + r['others'][t]
            self.assertAlmostEqual(tot, g, delta=1e-6 * (1 + abs(g)))
            self.assertAlmostEqual(r['inter'][t], 0, delta=1e-6 * (1 + abs(g)))

    def test_driver_with_holes(self):
        """A driver missing in B for some periods: A's value is used there, with a note, and no crash."""
        from impact.explain import explain
        cols = ['X1', 'X2', 'Y']
        ra = [[1, 2, 3]] * 8
        rb = [[1 + t, None if t in (4, 5) else 2 + t, None] for t in range(8)]
        for r in rb:
            r[2] = r[0] + (r[1] if r[1] is not None else 2)
        with tempfile.TemporaryDirectory() as d:
            M = model(['--a', write(d, 'a.csv', table(cols, ra)), '--b', write(d, 'b.csv', table(cols, rb)),
                       '--eq', write(d, 'eq.txt', 'Y = X1 + X2\n')])
            out = explain(M, ['X1', 'X2'], ['Y'], True)
        self.assertFalse(out.get('error'))
        self.assertTrue(any('no value in B' in n for n in out['notes']), out['notes'])
        r = out['results'][0]
        for t, g in enumerate(r['gap']):
            if g is not None:
                self.assertAlmostEqual(sum(c[t] for c in r['c']) + r['others'][t], g, places=6)


class Loops(unittest.TestCase):
    def test_loop_plain_iteration_cannot_solve(self):
        """Y = X + 1.5*Z, Z = Y: plain iteration explodes, Newton finds Y = -2X. The split must still add up."""
        from impact.explain import explain
        cols = ['X', 'W', 'Y', 'Z']
        ra = [[1, 1, -2, -2]] * 8
        rb = [[1 + t, 1 + 0.5 * t, -2 * (1 + t) - 0, -2 * (1 + t)] for t in range(8)]
        for r in rb:
            r[2] = r[3] = -2 * r[0]
        with tempfile.TemporaryDirectory() as d:
            M = model(['--a', write(d, 'a.csv', table(cols, ra)), '--b', write(d, 'b.csv', table(cols, rb)),
                       '--eq', write(d, 'eq.txt', 'Y = X + 1.5*Z\nZ = Y\n')])
            out = explain(M, ['X', 'W'], ['Y'], True)
        r = out['results'][0]
        self.assertAlmostEqual(r['c'][0][-1], -14, places=6)
        self.assertAlmostEqual(r['c'][1][-1], 0, places=9)
        self.assertFalse(any('no solution' in n for n in out['notes']), out['notes'])


class RandomModels(unittest.TestCase):
    def test_short_random_run(self):
        r = subprocess.run([sys.executable, os.path.join(ROOT, 'tests', 'fuzz_attribution.py'), '25', '11'],
                           capture_output=True, text=True, cwd=ROOT, timeout=900)
        self.assertIn('0 with a failed property, 0 crashes', r.stdout + r.stderr, (r.stdout + r.stderr)[-3000:])


if __name__ == '__main__':
    unittest.main()
