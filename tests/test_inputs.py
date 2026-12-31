"""Reading messy files: dates, numbers, separators, layouts; and a short dirty-input fuzz run.
The long fuzz: python tests/fuzz_inputs.py 400"""
import os
import random
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tests"))

from engine import files  # noqa: E402
from engine.data import load_scenario  # noqa: E402
from engine.files import _num, parse_period  # noqa: E402


def write(d, name, text, enc='utf-8'):
    p = os.path.join(d, name)
    with open(p, 'w', encoding=enc, newline='') as f:
        f.write(text)
    return p


class Periods(unittest.TestCase):
    def test_quarter_styles(self):
        for t in ('2026Q1', '2026 Q1', 'Q1 2026', '2026-Q1', '1Q26', '1Q2026', 'Q1-26', '2026q1'):
            self.assertEqual(parse_period(t)[1], '2026Q1', t)

    def test_dates(self):
        for t in ('2026-03-31', '3/31/2026', '31/03/2026', '31.03.2026', '2026-03-31 00:00:00'):
            self.assertEqual(parse_period(t)[1], '2026-03-31', t)
        self.assertEqual(parse_period('Mar-2026')[1], '2026M03')
        self.assertEqual(parse_period('2026/03')[1], '2026M03')
        self.assertIsNone(parse_period('2026.03'))          # could be a number

    def test_files_in_different_styles_line_up(self):
        with tempfile.TemporaryDirectory() as d:
            a = write(d, 'a.csv', 'date,X\n2026Q1,1\n2026Q2,2\n2026Q3,3\n2026Q4,4\n')
            b = write(d, 'b.csv', 'date,X\n31/03/2026,1\n30/06/2026,2\n30/09/2026,3\n31/12/2026,5\n')
            c = write(d, 'c.csv', 'date,X\n01/01/2026,1\n01/04/2026,2\n01/07/2026,3\n01/10/2026,5\n')   # day first
            e = write(d, 'e.csv', 'date,X\nMar-26,1\nJun-26,2\nSep-26,3\nDec-26,5\n')
            for p in (a, b, c, e):
                self.assertEqual(sorted(load_scenario([p], 'x').keys.values()), ['2026Q1', '2026Q2', '2026Q3', '2026Q4'], p)

    def test_unsorted_periods(self):
        with tempfile.TemporaryDirectory() as d:
            p = write(d, 'a.csv', 'date,X\n2026Q3,3\n2026Q1,1\n2026Q4,4\n2026Q2,2\n')
            sc = load_scenario([p], 'x')
            bid, arr = sc.series['X']
            self.assertEqual([sc.keys[k] for k in sc.blocks[bid]], ['2026Q1', '2026Q2', '2026Q3', '2026Q4'])
            self.assertEqual(list(arr), [1, 2, 3, 4])


class Numbers(unittest.TestCase):
    def test_formats(self):
        for t, v in (('1,234.5', 1234.5), ('$1,234.5', 1234.5), ('(12.5)', -12.5), ('\u221212.5', -12.5),
                     ('12.5%', 12.5), (' 12.5 ', 12.5), ('1.2E+03', 1200.0), ('-$12', -12.0), ('#N/A', None),
                     ('n/a', None), ('..', None), ('see note', None)):
            r = _num(t)
            self.assertTrue((r != r) if v is None else r == v, (t, r))

    def test_decimal_comma_file(self):
        with tempfile.TemporaryDirectory() as d:
            p = write(d, 'a.csv', 'date;X;Y\n2026Q1;1234,5;1.234,5\n2026Q2;2,25;3\n2026Q3;0,5;4\n')
            sc = load_scenario([p], 'x')
            self.assertEqual(list(sc.series['X'][1]), [1234.5, 2.25, 0.5])
            self.assertEqual(sc.series['Y'][1][0], 1234.5)

    def test_options_override_the_guess(self):
        with tempfile.TemporaryDirectory() as d:
            p = write(d, 'a.csv', 'date|X\n2026Q1|1,5\n2026Q2|2,5\n2026Q3|3,5\n')
            files.DECIMAL[0], files.DELIM[0] = ',', '|'
            try:
                sc = load_scenario([p], 'x')
            finally:
                files.DECIMAL[0], files.DELIM[0] = None, None
            self.assertEqual(list(sc.series['X'][1]), [1.5, 2.5, 3.5])


class Layouts(unittest.TestCase):
    def test_title_rows_footnotes_units_latin1(self):
        with tempfile.TemporaryDirectory() as d:
            text = ('Scenario export\nGenerated today\n\ndate,GDP,HPI\nunits,$ millions,index\n'
                    '2026Q1,100,1\n2026Q2,101,2\n2026Q3,102,3\n\nSource: model run\n')
            p = write(d, 'a.csv', '\ufeff' + text.replace('Generated', 'G\u00e9n\u00e9r\u00e9'), enc='utf-8')
            q = write(d, 'b.csv', text.replace('Generated', 'G\u00e9n\u00e9r\u00e9'), enc='latin-1')
            for f in (p, q):
                sc = load_scenario([f], 'x')
                self.assertEqual(list(sc.series['GDP'][1]), [100, 101, 102])

    def test_long_format_under_a_title(self):
        with tempfile.TemporaryDirectory() as d:
            p = write(d, 'a.csv', 'My export\n\nseries,date,value\nX,2026Q2,2\nX,2026Q1,1\nX,2026Q3,3\n')
            self.assertEqual(list(load_scenario([p], 'x').series['X'][1]), [1, 2, 3])

    def test_duplicates_are_named(self):
        with tempfile.TemporaryDirectory() as d:
            p = write(d, 'a.csv', 'date,X,X\n2026Q1,1,9\n2026Q2,2,9\n2026Q3,3,9\n')
            sc = load_scenario([p], 'x')
            self.assertTrue(any('X (different values)' in n for n in sc.notes))


class DirtyFuzz(unittest.TestCase):
    def test_short_fuzz_run(self):
        sys.argv = ['fuzz', '40', '11']
        import fuzz_inputs
        self.assertEqual(fuzz_inputs.main(), 0)


if __name__ == '__main__':
    unittest.main()
