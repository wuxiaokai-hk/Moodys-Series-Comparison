"""Equations: reading EViews equation files (estimation output, model text, .prg) into Equation objects."""
import os
import re
from collections import Counter

from engine.files import read_grid
from engine.formulas import EXCLUDE, FUNCS, ParseError, ast_has, ast_vars, expand_user, parse_expr, tokenize


def ast_text(node):
    k = node[0]
    if k == 'num':
        v = node[1]
        return ('%d' % v) if v.is_integer() else ('%g' % v)
    if k == 'var':
        return node[1] if node[2] == 0 else '%s(%d)' % (node[1], node[2])
    if k == 'coef':
        return 'C(%d)' % node[1]
    if k == 'neg':
        return '-' + ast_text(node[1])
    if k == 'bin':
        return '%s%s%s' % (ast_text(node[2]), node[1], ast_text(node[3]))
    if k == 'call':
        return '%s(%s)' % (node[1], ','.join(ast_text(a) for a in node[2]))
    if k == 'str':
        return '"%s"' % node[1]
    return '?'


class Equation:
    __slots__ = ('target', 'lhs', 'rhs', 'lhs_vars', 'rhs_vars', 'drivers', 'text',
                 'kind', 'evaluable', 'source', 'why')

    def __init__(self, target, drivers, text, kind, source, lhs=None, rhs=None,
                 lhs_vars=(), rhs_vars=(), evaluable=False, why=''):
        self.target = target
        self.drivers = list(drivers)
        self.text = text
        self.kind = kind
        self.source = source
        self.lhs, self.rhs = lhs, rhs
        self.lhs_vars, self.rhs_vars = list(lhs_vars), list(rhs_vars)
        self.evaluable = evaluable
        self.why = why


_NAME_SCAN = re.compile(r'(?<![\w$.@%#])([A-Za-z_][A-Za-z0-9_$.%#]*)')


def _scan_names(s):
    out = []
    for m in _NAME_SCAN.finditer(s):
        nm = m.group(1).upper()
        if nm in FUNCS or nm in EXCLUDE or nm in out:
            continue
        out.append(nm)
    return out


def _split_terms(s):
    terms, depth, cur = [], 0, ''
    for ch in s:
        if ch == '(':
            depth += 1
        elif ch == ')':
            depth -= 1
        if ch.isspace() and depth == 0:
            if cur:
                terms.append(cur)
            cur = ''
        else:
            cur += ch
    if cur:
        terms.append(cur)
    return terms


_SKIP_START = re.compile(
    r'^(for|next|if|endif|else|while|wend|smpl|include|call|subroutine|endsub|string|scalar|'
    r'vector|matrix|show|freeze|delete|wfopen|wfsave|pageselect|assign|solve|output|close|exit|'
    r'stop|logmode|model|copy|fetch|store|group|graph|table|text|coef|sample|pagecreate|wfcreate|'
    r'open|save|print|setmaxerrs|mode|tic|toc|statusline)\b', re.I)


_SPEC = re.compile(r'^(?:equation\s+)?(?:[A-Za-z_][\w$]*\.)?(ls|tsls|gmm|nls|arch|binary|logit|probit|'
                   r'glm|ardl|qreg|robustls|cointreg)\b(?:\([^)]*\))?\s*', re.I)


def _strip_comment(s):
    """Drop a trailing EViews comment (' ...) that is not inside a quoted string."""
    inq = False
    for i, ch in enumerate(s):
        if ch == '"':
            inq = not inq
        elif ch == "'" and not inq:
            return s[:i].rstrip()
    return s


def _drop_error_terms(s):
    """Remove EViews error-term options "[ar(1)=0.8, uncond, ...]" and the + that joins them to the formula.
    Scans character by character: brackets inside quotes and a missing closing ] are handled.
    Returns (formula without them, list of the removed [..] parts)."""
    out, found, i, n = [], [], 0, len(s)
    while i < n:
        if s[i] != '[':
            out.append(s[i]); i += 1; continue
        j, q = i + 1, None                      # find the matching ]
        while j < n:
            c = s[j]
            if q:
                if c == q:
                    q = None
            elif c in '"\'':
                q = c
            elif c == ']':
                break
            j += 1
        found.append(s[i:j + 1].strip() if j < n else s[i:].strip() + ']')
        head = ''.join(out).rstrip()
        if head.endswith('+'):                   # "... + [..]"
            head = head[:-1].rstrip()
            out = [head + ' ']
            i = j + 1
        else:                                    # "[..] + ..." or "= [..]"
            out = [head + ' ']
            k = j + 1
            while k < n and s[k].isspace():
                k += 1
            i = k + 1 if k < n and s[k] == '+' else j + 1
    return re.sub(r'\s{2,}', ' ', ''.join(out)).strip(), found


def parse_equation_line(raw, source):
    """Parse one logical line of EViews text. Returns Equation, ('addlink', y, af) or None."""
    s = raw.strip()
    if not s or s[0] in "'#;!%{" or s.startswith('//'):
        return None
    # characters pasted from Word / Excel
    s = (s.replace('\u2212', '-').replace('\u2013', '-').replace('\u2014', '-').replace('\u00a0', ' ')
          .replace('\u201c', '"').replace('\u201d', '"').replace('\t', ' ')
          .replace('\uff0b', '+').replace('\uff3b', '[').replace('\uff3d', ']').replace('\uff08', '(')
          .replace('\uff09', ')').replace('\uff1d', '=').replace('\uff0c', ',').replace('\u3000', ' '))
    s = re.sub('[\u200b\u200c\u200d\u2060\ufeff\u00ad]', '', s)    # invisible characters
    # scientific notation written with spaces or a D: "1.5E -05", "1.5 E-05", "1.5D-05" -> 1.5E-05
    s = re.sub(r'(?<![A-Za-z0-9_$.%#])(\d+\.?\d*|\.\d+)\s*[eEdD]\s*([-+]?)\s*(\d+)(?![A-Za-z0-9_$.%#(])',
               lambda m: '%sE%s%s' % (m.group(1), m.group(2), m.group(3)), s)
    s = _strip_comment(s)
    shown = s.strip()                       # what the user sees, error-term options included
    # error terms written as an added term: "... + [ar(1)=0.13, ...]" or "[ar(1)=.1] + ..."
    s, _br = _drop_error_terms(s)
    s = re.sub(r'[+\-*/^]\s*$', '', s.strip()).strip()   # a dangling operator left at the end
    s = re.sub(r'=\s*\+', '= ', s)
    s = re.sub(r"\s{2,}", " ", s)
    if not s or s.startswith(':'):
        return None
    m = re.match(r'^@ADD\w*\s*(?:\([^)]*\))?\s+(\S+)\s+(\S+)', s, re.I)
    if m:
        return ('addlink', m.group(1).upper(), m.group(2).upper())
    if _SKIP_START.match(s):
        return None
    kind = 'equation'
    m = re.match(r'^@IDENTITY\s+', s, re.I)
    if m:
        kind, s = 'identity', s[m.end():]
    m = re.match(r'^(series|genr|frml)\s+', s, re.I)
    if m:
        kind, s = 'identity', s[m.end():]
    spec = False
    m = _SPEC.match(s)
    if m:
        spec, s = True, s[m.end():]
        if s.lower().startswith('equation '):
            return None
    if s.startswith('@'):
        return None
    text = s.strip()
    br = _drop_error_terms(shown)[1]
    if br:
        text = text + '   ' + ' '.join(b.strip() for b in br)
    why = ''
    try:
        toks = tokenize(s)
    except ParseError as e:
        toks = None
        why = str(e)
    if toks is not None:
        depth, eqi = 0, -1
        for i, (kd, v) in enumerate(toks):
            if kd != 'op':
                continue
            if v == '(':
                depth += 1
            elif v == ')':
                depth -= 1
            elif v == '=' and depth == 0:
                eqi = i
                break
        if eqi > 0:
            try:
                lhs = expand_user(parse_expr(toks[:eqi]))
                rhs = expand_user(parse_expr(toks[eqi + 1:]))
            except ParseError as e:
                lhs = rhs = None
                why = str(e)
                if eqi + 1 >= len(toks):
                    why = 'nothing after "="'

            if lhs is not None:
                lv, rv = ast_vars(lhs), ast_vars(rhs)
                if not lv:
                    return None
                tgt = lv[0]
                drivers = rv + [v for v in lv[1:] if v not in rv]
                coef = ast_has(rhs, ('coef',)) or ast_has(lhs, ('coef',))
                return Equation(tgt, drivers, text, kind, source, lhs, rhs, lv, rv,
                                evaluable=not coef,
                                why='has unsubstituted coefficients C(i)' if coef else '')
        elif eqi < 0 and spec:
            terms = _split_terms(s)
            names = []
            for t in terms:
                try:
                    names.append(ast_vars(parse_expr(tokenize(t))))
                except ParseError:
                    names.append(_scan_names(t))
            if not names or not names[0]:
                return None
            tgt = names[0][0]
            drivers = []
            for lst in names[1:] + [names[0][1:]]:
                for v in lst:
                    if v not in drivers:
                        drivers.append(v)
            return Equation(tgt, drivers, text, 'spec', source,
                            why='specification only (no coefficients)')
    # fallback: dependencies only
    if '=' not in s:
        return None
    left, right = s.split('=', 1)
    lv, rv = _scan_names(left), _scan_names(right)
    if not lv:
        return None
    return Equation(lv[0], rv + [v for v in lv[1:] if v not in rv], text, kind, source,
                    why='could not parse: %s' % (why or 'unknown problem'))


def _eq_sig(e):
    """What counts as 'the same equation': same parsed formula (spacing, case and error-term options ignored)."""
    if e.lhs is not None and e.rhs is not None:
        return ast_text(e.lhs) + '=' + ast_text(e.rhs)
    return re.sub(r'\s+', '', _drop_error_terms(e.text)[0]).upper()


_PASTED = str.maketrans({'\u2212': '-', '\u2013': '-', '\u2014': '-', '\uff0b': '+', '\uff1d': '=', '\u00a0': ' ',
                         '\uff08': '(', '\uff09': ')', '\uff0c': ',', '\u3000': ' ', '\t': ' '})


def _logical_lines(text):
    out, buf = [], ''
    for line in text.translate(_PASTED).splitlines():
        st = line.strip()
        if st and not st.startswith(("'", '#', '//')) and "'" in st:
            st = _strip_comment(st)                 # a trailing comment must not swallow a continued line
        if not st:
            if buf:
                out.append(buf)
                buf = ''
            continue
        if not buf and out and re.match(r'^[-+*/^]\s*\S', st) and not out[-1].startswith(("'", '#', '//')):
            buf = out.pop()                       # "- 0.002*D(R)" after a blank line still belongs above
        if buf and re.search(r'\s_$', buf):          # EViews line continuation: "... + _"
            buf = buf[:-1].rstrip() + ' ' + st
            continue
        if buf and (buf.count('(') > buf.count(')') or buf.count('[') > buf.count(']') or re.search(r'[-+*/^(,=]\s*$', buf)
                    or re.match(r'^[-+*/^]', st)) and not st.startswith(("'", ':', '@')):
            buf += ' ' + st
        else:
            if buf:
                out.append(buf)
            buf = st
    if buf:
        out.append(buf)
    return out


EQ_EXT = {'.txt', '.prg', '.eq', '.eqs', '.mod', '.model', '.eviews', '.text'}


def load_equations(paths):
    eqs, addlinks, stats, fails = {}, {}, Counter(), []
    files = []
    for p in paths:
        if os.path.isdir(p):
            for root, _, fs in os.walk(p):
                for f in sorted(fs):
                    if os.path.splitext(f)[1].lower() in EQ_EXT:
                        files.append(os.path.join(root, f))
        else:
            files.append(p)
    for f in files:
        ext = os.path.splitext(f)[1].lower()
        if ext in ('.csv', '.tsv', '.xlsx', '.xlsm'):
            grid, _ = read_grid(f)
            lines = [str(c) for r in grid for c in r if c and ('=' in str(c) or _SPEC.match(str(c).strip()))]
        else:
            with open(f, 'r', encoding='utf-8-sig', errors='replace') as fh:
                lines = _logical_lines(fh.read())
        stats['files'] += 1
        for ln in lines:
            stats['lines'] += 1
            r = parse_equation_line(ln, os.path.basename(f))
            if r is None:
                if '=' in ln and len(fails) < 30 and not _SKIP_START.match(ln.strip()):
                    fails.append(ln[:160])
                continue
            if isinstance(r, tuple):
                addlinks[r[1]] = r[2]
                continue
            stats['parsed'] += 1
            prev = eqs.get(r.target)
            if prev is not None:
                stats['duplicate targets'] += 1
                if prev.evaluable and not r.evaluable:
                    continue
            eqs[r.target] = r
    stats['equations'] = len(eqs)
    stats['evaluable'] = sum(1 for e in eqs.values() if e.evaluable)
    return eqs, addlinks, stats, fails
