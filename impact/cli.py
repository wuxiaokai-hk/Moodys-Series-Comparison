"""
impact_explain: why did these results move?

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
  python3 impact_explain.py report --a ... --b ... --eq ... \
        --drivers "FOIL, FRFED, FC$.IUSA_A" --results "FGDP$.IUSA, FHPI.*" -o why.html

Driver and result lists: names, comma or new-line separated, wildcards (FHPI.*), a geography code
(ICAN = every *.ICAN), a file with names. An add-factor driver: its series name (FC$.IUSA_A) or AF:FC$.IUSA.
Standard library only. Data loading, equations and solver come from scenario_compare.py (same folder).
"""
import argparse
import sys

from engine.build import build_model
from impact.explain import explain, split_tokens, write_csv
from impact.page import _say, render, serve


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
        sp.add_argument('--method', choices=['shapley', 'one'], default='shapley',
                        help='how to split: shapley = fair split, the parts add up exactly (default); '
                             'one = each driver alone, the rest shown as interaction')
        sp.add_argument('--no-hold', action='store_true',
                        help='let the other listed drivers respond when measuring each one (effects overlap)')
        sp.add_argument('--name-a')
        sp.add_argument('--name-b')
        sp.add_argument('--sheet')
        sp.add_argument('--decimal', choices=['.', ','], help='decimal separator in the data files (default: guess per file)')
        sp.add_argument('--sep', choices=['comma', 'semicolon', 'tab', 'pipe'], help='column separator (default: guess)')
        sp.add_argument('--day-first', action='store_true', help='dates like 03/06/2026 are 3 June (default: guess)')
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
    from engine import files as _files
    _files.DECIMAL[0] = getattr(args, 'decimal', None)
    _files.DELIM[0] = {'comma': ',', 'semicolon': ';', 'tab': '\t', 'pipe': '|'}.get(getattr(args, 'sep', None))
    _files.DAY_FIRST[0] = bool(getattr(args, 'day_first', False))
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
    M, _, _ = build_model(args)
    if args.cmd == 'serve':
        serve(M, args)
        return 0
    if not (args.drivers and args.results):
        raise SystemExit('report needs --drivers and --results (or use serve to type them in the page)')
    data = explain(M, split_tokens(args.drivers), split_tokens(args.results), not args.no_hold, say=_say(args),
                   method=args.method)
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
