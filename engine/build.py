"""Building a Model from command-line options: loading files, --target / --area / --exog, layers."""
import os
import re
import sys
import time
from collections import Counter, defaultdict

from engine.files import read_xlsx
from engine.data import load_meta, load_scenario
from engine.equations import load_equations
from engine.graph import compute_layers
from engine.model import Model


def _norm(M, name):
    n = name.strip().upper()
    if n in M.a or n in M.b or n in M.eqs or n in M.children:
        return n
    cands = [x for x in set(M.a) | set(M.b) if n in x][:10]
    raise SystemExit('%s not found.%s' % (name, (' Did you mean: ' + ', '.join(sorted(cands))) if cands else ''))


def _expand_focus(M, specs):
    """--focus values: names, comma lists, or wildcards (*_ICAN, FGDP*, ?LBR.*), case-insensitive.
    Wildcards keep only series that differ between the scenarios."""
    import fnmatch
    out = []
    for spec in specs or []:
        for f in spec.split(','):
            f = f.strip().upper()
            if not f:
                continue
            if any(c in f for c in '*?['):
                hits = sorted(n for n in M.differs if fnmatch.fnmatchcase(n, f))
                if not hits:
                    print('--focus %s: no changed series match' % f, file=sys.stderr)
                elif M.verbose:
                    print('--focus %s: %d changed series' % (f, len(hits)), file=sys.stderr)
                out += hits
            else:
                out.append(_norm(M, f))
    return list(dict.fromkeys(out))


# --------------------------------------------------------------------------
# CLI


# --------------------------------------------------------------------------


def build_model(args):
    t0 = time.time()
    say = (lambda m: print(m, file=sys.stderr)) if not getattr(args, 'quiet', False) else (lambda m: None)
    say('Loading scenario A ...')
    A = load_scenario(args.a, args.name_a or _label(args.a), args.sheet)
    say('Loading scenario B ...')
    B = load_scenario(args.b, args.name_b or _label(args.b), args.sheet)
    eqs, addl, eqstats, fails = {}, {}, None, []
    eqs_b = None
    src_a = getattr(args, 'eq_a', None) or args.eq
    src_b = getattr(args, 'eq_b', None)
    if src_a:
        say('Reading equations%s ...' % (' for A' if src_b else ''))
        eqs, addl, eqstats, fails = load_equations(src_a)
    if src_b:
        say('Reading equations for B ...')
        eqs_b, addl_b, st_b, fails_b = load_equations(src_b)
        addl = dict(addl_b, **addl)
        eqstats = Counter(eqstats or {})
        for k, v in st_b.items():
            eqstats['B ' + k] = v
        fails = list(fails) + ['(B) ' + f for f in fails_b]
        if not src_a:
            eqs = {}
    meta = load_meta(args.meta) if args.meta else None
    exog_names = set(load_exog(args.exog))
    lp = defaultdict(set)
    for E in (eqs, eqs_b or {}):
        for n, e in E.items():
            if n not in exog_names:
                lp[n].update(d for d in e.drivers if d != n)
    allnames = set(A.series) | set(B.series) | set(eqs) | set(eqs_b or {})
    area, area_label = None, None
    if getattr(args, 'area', None):
        area, area_label = _match_spec(allnames, args.area, '--area', say), ', '.join(args.area)
    elif getattr(args, 'target', None):
        area, area_label = _match_spec(allnames, args.target, '--target', lambda m: None), ', '.join(args.target)
    if getattr(args, 'target_exog', False) and getattr(args, 'target', None):
        # everything outside the target is exogenous: only the target's own equations are links
        tset = _match_spec(allnames, args.target, '--target', lambda m: None)
        lp = {n: ds for n, ds in lp.items() if n in tset}
    t1 = time.time()
    args.layers = compute_layers(lp, area)
    args.layers_area = (sorted(area) if area else None, area_label)
    args.area_out = _area_outputs(area, eqs, eqs_b, exog_names, A, B) if area else None
    say('Layers%s: longest chain %d%s, %d variables in %.1fs'
        % (' (target equations only, --target-exog)' if getattr(args, 'target_exog', False) else '',
           max((v[0] for v in args.layers.values()), default=0),
           (', into %s %s' % (area_label, max((v[1] for v in args.layers.values() if v[1] is not None), default=0)))
           if area else '', len(args.layers), time.time() - t1))
    if getattr(args, 'target', None):
        args.target_set = _apply_target(args.target, A, B, eqs, eqs_b, addl, load_exog(args.exog),
                                        args.af_suffix, say, outside_exog=getattr(args, 'target_exog', False))
    elif getattr(args, 'target_exog', False):
        raise SystemExit('--target-exog needs --target')
    M = Model(A, B, eqs, addl, start=args.start, end=args.end, tol=args.tol, geo_sep=args.geo_sep,
              adj_threshold=args.adj_threshold, meta=meta, verbose=not getattr(args, 'quiet', False),
              af_suffix=args.af_suffix, exog=load_exog(args.exog), eqs_b=eqs_b)
    say('Loaded %d + %d series, %d periods, %d equations in %.1fs'
        % (len(A.series), len(B.series), M.T, len(eqs), time.time() - t0))
    return M, eqstats, fails


def _match_spec(names, spec_list, opt, say):
    """Names matching --target / --area specs: exact names, wildcards (*_ICAN), or a bare geography code
    (ICAN = *.ICAN and *_ICAN); comma lists allowed."""
    import fnmatch
    out = set()
    for spec in spec_list or ():
        for f in re.split(r'[,;\s]+', spec):
            f = f.strip().strip('"\'').upper()
            if not f:
                continue
            if any(c in f for c in '*?['):
                hit = {n for n in names if fnmatch.fnmatchcase(n, f)}
            elif f in names:
                hit = {f}
            else:
                code = f.lstrip('._')
                hit = {n for n in names if n.endswith('.' + code) or n.endswith('_' + code)}
            if not hit:
                say('%s %s: nothing matches' % (opt, f))
            out |= hit
    return out


def _area_outputs(area, eqs, eqs_b, exog, A, B):
    """Variables outside the area whose equations use an area variable directly (one step, no tracing),
    with the area variables each one uses and its gap B - A (%) in the last period both scenarios have."""
    area = set(area)
    outs = defaultdict(set)
    for E in (eqs, eqs_b or {}):
        for n, e in E.items():
            if n in area or n in exog:
                continue
            for d in e.drivers:
                if d in area:
                    outs[n].add(d)

    def last_gap(n):
        if n not in A.series or n not in B.series:
            return None
        (ba, xa), (bb, xb) = A.series[n], B.series[n]
        va = {k: v for k, v in zip(A.blocks[ba], xa) if v == v}
        vb = {k: v for k, v in zip(B.blocks[bb], xb) if v == v}
        ks = sorted(set(va) & set(vb))
        if not ks:
            return None
        a, b = va[ks[-1]], vb[ks[-1]]
        return 0.0 if a == b else ((b - a) / abs(a) * 100 if a else None)
    return [[n, sorted(ts), last_gap(n)] for n, ts in sorted(outs.items(), key=lambda kv: (-len(kv[1]), kv[0]))]


def _apply_target(spec_list, A, B, eqs, eqs_b, addl, exog, af_suffix, say, outside_exog=False):
    """--target: keep only the target variables and every series that feeds them through the equations
    (directly or via any chain, lags included), plus their add-factor series. Everything else is dropped
    before the model is built, so all results are unchanged for the kept variables, only faster.
    A spec is an exact name, a wildcard (*_ICAN, FGDP*), or a bare geography code (ICAN = *.ICAN and *_ICAN).
    outside_exog (--target-exog): only the targets keep their equations; every other variable their equations
    use is taken as given from each scenario's data (exogenous), and nothing upstream of it is kept."""
    names = set(A.series) | set(B.series) | set(eqs) | set(eqs_b or {})
    targets = _match_spec(names, spec_list, '--target', say)
    if not targets:
        raise SystemExit('--target matched no series')
    exog = set(exog or ())
    drivers = defaultdict(set)
    for E in (eqs, eqs_b or {}):
        for n, e in E.items():
            if n not in exog:
                drivers[n].update(d for d in e.drivers if d != n)
    for y, af in (addl or {}).items():
        drivers[y].add(af)
    keep, stack = set(targets), list(targets)
    while stack:
        n = stack.pop()
        for d in drivers.get(n, ()):
            if d not in keep:
                keep.add(d)
                if not outside_exog:           # with --target-exog, stop at the first variable outside
                    stack.append(d)
    # add-factor series named by suffix (GDP.US_A or GDP_A.US) of kept variables
    sufs = [x.strip().upper() for x in (af_suffix or '').split(',') if x.strip()]
    for n in set(A.series) | set(B.series):
        if n in keep:
            continue
        for sf in sufs:
            base = [n[:-len(sf)]] if n.endswith(sf) else []
            for sep in ('.', '_'):
                if sf + sep in n:
                    base.append(n.replace(sf + sep, sep, 1))
            if any(b in (targets if outside_exog else keep) for b in base):
                keep.add(n)
                break
    total = len(set(A.series) | set(B.series))
    for sc in (A, B):
        sc.series = {n: v for n, v in sc.series.items() if n in keep}
    for E in (eqs, eqs_b):
        if E is not None:
            for n in [n for n in E if n not in keep]:
                del E[n]
    for y in [y for y in (addl or {}) if y not in keep]:
        del addl[y]
    if outside_exog:
        # add-factor series of the targets are not outside inputs
        afs = set((addl or {}).values()) | {a for a in keep - targets
                                             if not any(a in e.drivers for E in (eqs, eqs_b or {})
                                                        for t, e in E.items() if t in targets)}
        n_off = 0
        for E in (eqs, eqs_b):
            if E is not None:
                for n in [n for n in E if n not in targets]:
                    del E[n]
                    n_off += 1
        for y in [y for y in (addl or {}) if y not in targets]:
            del addl[y]
        say('--target-exog: %d variables outside the target feed it directly; they are taken as given '
            '(exogenous) from each scenario, %d of their equations switched off'
            % (len(keep - targets - afs), n_off))
    say('--target: %d target variables; keeping %d of %d series (the targets and everything that feeds them)'
        % (len(targets), len(set(A.series) | set(B.series)), total))
    return targets


def load_exog(items):
    names = []
    for it in items or ():
        if os.path.isfile(it):
            if os.path.splitext(it)[1].lower() in ('.xlsx', '.xlsm'):
                text = ' '.join(str(c) for r in read_xlsx(it) for c in r)
            else:
                with open(it, 'r', encoding='utf-8-sig', errors='replace') as f:
                    text = f.read()
        else:
            text = it
        for tok in re.split(r'[\s,;]+', text):
            tok = tok.strip().strip('"\'').upper()
            if tok and not tok.startswith(("'", '#')):
                names.append(tok)
    return names


def _label(paths):
    return os.path.splitext(os.path.basename(paths[0]))[0]
