"""
scenario_compare.py - make sense of two EViews-style macro scenarios (any vendor or in-house model).

Standard library only (Python 3.8+). No pip installs, no openpyxl/pandas.

Commands
  report    interactive HTML report: key changes, where the scenario starts,
            driver decomposition for each variable, path tracing X -> Y
  top       print the biggest changes (optionally save all stats to CSV)
  explain   contribution of each input (and the add-factor) to the gap of VAR
  addfactors  formula vs add-factor share of the gap, for every equation
  impact    can X affect Y, and by how much? (re-solves the equations with only X changed)
  attribute split the gap of Y across every scenario shock upstream of it
  influence if X changes, how many variables move and by how much
  path      the channels through which X reaches Y
  serve     the report in your browser, plus exact impact / attribution on demand
  info      what was loaded (layout detected, periods, equations parsed)

Examples
  python scenario_compare.py report  --a base.csv --b s3.csv --eq model.txt -o compare.html
  python scenario_compare.py top     --a base.csv --b s3.csv -n 40
  python scenario_compare.py explain FGDP$.IUSA --a base.csv --b s3.csv --eq model.txt
  python scenario_compare.py path FOIL FHPI.IOH --a base.csv --b s3.csv --eq model.txt

Run any command with -h for all options.
"""
import argparse

from engine.build import build_model, load_exog
from compare.report import build_report, cmd_serve
from compare.commands import (
    cmd_addfactors, cmd_attribute, cmd_check, cmd_explain, cmd_groups, cmd_impact, cmd_importance,
    cmd_influence, cmd_info, cmd_layers, cmd_mask, cmd_path, cmd_top)


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest='cmd')

    def common(sp):
        sp.add_argument('--a', action='append', required=True, metavar='FILE',
                        help='scenario A data (csv/tsv/xlsx). Repeat to combine several files.')
        sp.add_argument('--b', action='append', required=True, metavar='FILE', help='scenario B data')
        sp.add_argument('--eq-a', action='append', metavar='PATH',
                        help='equations of scenario A only, when A and B use different equations (repeatable)')
        sp.add_argument('--eq-b', action='append', metavar='PATH',
                        help='equations of scenario B only; differences from A are reported as "equation changed"')
        sp.add_argument('--eq', action='append', metavar='PATH',
                        help='equation text file(s) or a folder of them (EViews syntax). Repeatable.')
        sp.add_argument('--name-a', help='label for A (default: file name)')
        sp.add_argument('--name-b', help='label for B')
        sp.add_argument('--sheet', help='xlsx sheet name or number (default: first)')
        sp.add_argument('--decimal', choices=['.', ','], help='decimal separator in the data files (default: guess per file)')
        sp.add_argument('--sep', choices=['comma', 'semicolon', 'tab', 'pipe'], help='column separator (default: guess)')
        sp.add_argument('--day-first', action='store_true', help='dates like 03/06/2026 are 3 June (default: guess)')
        sp.add_argument('--meta', help='optional CSV with series name + description columns')
        sp.add_argument('--start', help='first period to compare (default: where scenarios first diverge)')
        sp.add_argument('--end', help='last period to compare (default: end of data)')
        sp.add_argument('--target', action='append', metavar='SPEC',
                        help='keep only these variables and everything that feeds them: a geography code (ICAN), '
                             'a wildcard ("*_ICAN"), names or a comma list; repeatable')
        sp.add_argument('--target-exog', action='store_true',
                        help='with --target: treat every variable outside the target as exogenous (taken from '
                             'each scenario), so only the target\'s own equations are solved')
        sp.add_argument('--map-geo', action='store_true',
                        help='group maps: split by geography first (default: by equation links at every level)')
        sp.add_argument('--map-boxes', type=int, default=40,
                        help='most boxes in one view of the group maps; groups are split into more levels to fit')
        sp.add_argument('--area', action='append', metavar='SPEC',
                        help='area for the Layers tab: longest chains that end in these variables (geography code, '
                             'wildcard or names; default: --target)')
        sp.add_argument('--tol', type=float, default=1e-6, help='relative tolerance for "differs" (default 1e-6)')
        sp.add_argument('--geo-sep', default='auto',
                        help='separator before the geography code: "." (FGDP.ICAN), "_" (FGDP_ICAN) or auto (default)')
        sp.add_argument('--adj-threshold', type=float, default=0.25,
                        help='flag a variable as "mostly add-factor" above this share of its change (0.25)')
        sp.add_argument('--exog', action='append', metavar='LIST',
                        help='variables the modeller set exogenously although they have an equation: a file '
                             '(names separated by spaces, commas or new lines) or a comma-separated list. Repeatable.')
        sp.add_argument('--af-suffix', default='_A',
                        help='suffix of add-factor series, e.g. GDP.US_A (default _A; comma-separate several)')
        sp.add_argument('--quiet', action='store_true')

    def report_opts(sp):
        sp.add_argument('--embed', default='auto',
                        help='series with charts + full detail in the report: a number, "all", or auto '
                             '(all if at most 5000 series changed, else the top 1500). Other series still get '
                             'their per-quarter shares.')
        sp.add_argument('--max-decomp', type=int, default=50000,
                        help='max equations analysed for driver contributions (default 50000)')
        sp.add_argument('--context', type=int, default=8, help='periods of history shown before the window (8)')
        sp.add_argument('--focus', action='append', help='variables to always include in full detail: a name, a comma list, or a wildcard '
                             'like "*_ICAN" (quote it); repeatable')
        sp.add_argument('--key', action='append', metavar='LIST',
                        help='key variables for the Summary tab (file or comma list); default: picked automatically')
        sp.add_argument('--summary-n', type=int, default=8,
                        help='how many key variables to pick automatically for the Summary tab (default 8; 0 = off)')
        sp.add_argument('--no-importance', dest='importance', action='store_false',
                        help='skip the Importance tab (it re-solves the model once per scenario shock)')
        sp.add_argument('--max-shocks', type=int, default=0,
                        help='Importance tab, exact method: only the N broadest shocks (0 = all)')
        sp.add_argument('--importance-method', choices=['fast', 'exact'], default='fast',
                        help='Importance tab: fast (one pass, default) or exact (re-solve per shock)')
        sp.add_argument('--influence-n', type=int, default=20,
                        help='scenario shocks whose influence is simulated for the Influence tab (default 20)')

    sp = sub.add_parser('report', help='build the interactive HTML report (a single file)')
    common(sp)
    report_opts(sp)
    sp.add_argument('-o', '--out', default='scenario_compare.html')

    sp = sub.add_parser('serve', help='same report, served locally, with exact impact X->Y and shock attribution')
    common(sp)
    report_opts(sp)
    sp.add_argument('--port', type=int, default=8765)
    sp.add_argument('--no-browser', action='store_true')

    sp = sub.add_parser('top', help='print the biggest changes')
    common(sp)
    sp.add_argument('-n', type=int, default=30)
    sp.add_argument('--geo', help='only this geography code, e.g. IUSA')
    sp.add_argument('--match', help='regex on name or description')
    sp.add_argument('--type', help='X=assumption, F=add-factor series, A=mostly add-factor, E=formula, N=not evaluable')
    sp.add_argument('--csv', help='write stats for ALL differing series to this CSV')

    sp = sub.add_parser('explain', help='contribution of each input to the gap of a variable')
    sp.add_argument('var')
    common(sp)
    sp.add_argument('--at', help='period to explain (default: end of window)')
    sp.add_argument('--depth', type=int, default=1, help='levels of inputs to follow (default 1)')
    sp.add_argument('--min-share', type=float, default=0.1, help='only follow inputs above this share (0.1)')
    sp.add_argument('--by-period', action='store_true', help='also print contributions period by period')

    sp = sub.add_parser('addfactors', help='formula vs add-factor share of the gap, for every equation')
    common(sp)
    sp.add_argument('-n', type=int, default=40)
    sp.add_argument('--all', action='store_true', help='include equations whose add-factor did not change')

    sp = sub.add_parser('impact', help='can X affect Y, and by how much? (re-solves the equations)')
    sp.add_argument('x')
    sp.add_argument('y', nargs='?')
    common(sp)
    sp.add_argument('--shock', help='hypothetical change in X instead of its A->B change: "1%%" or "0.25" (units)')
    sp.add_argument('--by-period', action='store_true')
    sp.add_argument('-n', type=int, default=30, help='rows when Y is omitted')

    sp = sub.add_parser('influence', help='if X changes, how many variables move and by how much')
    sp.add_argument('x', nargs='?', help='variable (omit: table of all scenario shocks)')
    common(sp)
    sp.add_argument('--shock', help='hypothetical change instead of the A->B change: "1%%" or "0.25" (units)')
    sp.add_argument('--thr', type=float, default=0.01, help='count a variable as moved above this %% of its level (0.01)')
    sp.add_argument('-n', type=int, default=25)

    sp = sub.add_parser('attribute', help='split the gap of Y across all scenario shocks upstream of it')
    sp.add_argument('y')
    common(sp)
    sp.add_argument('-n', type=int, default=25)

    sp = sub.add_parser('path', help='the channels through which X reaches Y')
    sp.add_argument('x')
    sp.add_argument('y')
    common(sp)
    sp.add_argument('-k', type=int, default=5, help='max number of paths')

    sp = sub.add_parser('importance', help='rank the scenario shocks by how much of all variables they explain')
    common(sp)
    sp.add_argument('--weight', choices=['all', 'concept', 'key'], default='concept',
                    help='average over all variables, per concept (each concept counts once), or key variables (default concept)')
    sp.add_argument('--max-shocks', type=int, default=0, help='exact method: only the N broadest shocks (0 = all)')
    sp.add_argument('--method', choices=['fast', 'exact'], default='fast',
                    help='fast: trace shocks through each equation\'s own gap split (one pass, default); '
                         'exact: re-solve the model once per shock (slow with many shocks)')
    sp.add_argument('--csv', help='write the ranking, and every variable x shock share, to CSV')
    sp.add_argument('-o', '--out', help='also write the full HTML report, opened on the Importance tab '
                                        '(with --geo / --weight already selected)')
    sp.add_argument('--embed', default='auto', help='with -o: series with full charts in the report (as in report)')
    sp.add_argument('--geo', help='only average over variables of these geographies, e.g. ICAN (comma list)')
    sp.add_argument('--match', help='only average over variables whose name or description matches (regex)')
    sp.add_argument('-n', type=int, default=30)
    sp.add_argument('--key', action='append', metavar='LIST', help='key variables for the "key" weighting')

    sp = sub.add_parser('check', help='list equations that cannot be used, with the reason, in a CSV')
    common(sp)
    sp.add_argument('-o', '--out', default='not_evaluable.csv')

    sp = sub.add_parser('layers', help='how many layers of variables each variable affects (longest chain)')
    common(sp)
    sp.add_argument('-n', type=int, default=25)
    sp.add_argument('--match', help='only variables matching this regex')
    sp.add_argument('--by-area', action='store_true', help='rank by the longest chain into --area / --target')

    sp = sub.add_parser('groups', help='groups of variables joined to the rest through few key variables')
    common(sp)
    sp.add_argument('-n', type=int, default=60, help='groups to list')
    sp.add_argument('--depth', type=int, default=2, help='levels of the tree to list')
    sp.add_argument('--max-keys', type=int, default=2, help='"isolated" = joined through this many key variables or fewer')

    sp = sub.add_parser('mask', help='print equations with error-term brackets with names/numbers hidden (safe to share)')
    sp.add_argument('--eq', '--eq-a', '--eq-b', action='append', required=True, help='equation file(s) or folder')
    sp.add_argument('--failed', action='store_true', help='only lines that cannot be used')
    sp.add_argument('--match', help='only lines matching this regex (default: lines with [ or ar(/ma()')
    sp.add_argument('-n', type=int, default=20)

    sp = sub.add_parser('info', help='show what was loaded and parsed')
    common(sp)

    args = p.parse_args(argv)
    from engine import files as _files
    _files.DECIMAL[0] = getattr(args, 'decimal', None)
    _files.DELIM[0] = {'comma': ',', 'semicolon': ';', 'tab': '\t', 'pipe': '|'}.get(getattr(args, 'sep', None))
    _files.DAY_FIRST[0] = bool(getattr(args, 'day_first', False))
    if not args.cmd:
        p.print_help()
        return 1
    if args.cmd == 'mask':
        cmd_mask(args)
        return 0
    M, eqstats, fails = build_model(args)
    if hasattr(args, 'key'):
        args.key_list = load_exog(args.key)
    if args.cmd == 'info':
        cmd_info(M, args, eqstats, fails)
    elif args.cmd == 'top':
        cmd_top(M, args)
    elif args.cmd == 'explain':
        cmd_explain(M, args)
    elif args.cmd == 'path':
        cmd_path(M, args)
    elif args.cmd == 'report':
        build_report(M, args, eqstats)
    elif args.cmd == 'layers':
        cmd_layers(M, args)
    elif args.cmd == 'groups':
        cmd_groups(M, args)
    elif args.cmd == 'importance':
        args.eqstats = eqstats
        cmd_importance(M, args)
    elif args.cmd == 'serve':
        cmd_serve(M, args, eqstats)
    elif args.cmd == 'addfactors':
        cmd_addfactors(M, args)
    elif args.cmd == 'impact':
        cmd_impact(M, args)
    elif args.cmd == 'attribute':
        cmd_attribute(M, args)
    elif args.cmd == 'influence':
        cmd_influence(M, args)
    elif args.cmd == 'check':
        cmd_check(M, args)
    return 0
