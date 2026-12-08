"""Number formatting and small text helpers shared by the tools."""
# --------------------------------------------------------------------------
# Formatting helpers


# --------------------------------------------------------------------------


def fmt(v, sig=4):
    if v is None or v != v:
        return 'n/a'
    if v == 0:
        return '0'
    if abs(v) >= 1e4:
        return '{:,.0f}'.format(v)
    return ('%.' + str(sig) + 'g') % v


def fpct(v):
    if v is None or v != v:
        return 'n/a'
    return '%+.2f%%' % v


def fsh(v):
    return '   n/a' if v is None or v != v else '%5.0f%%' % (100 * v)


def _r(v, sig=6):
    if v is None or v != v or v in (float('inf'), float('-inf')):
        return None
    if v == 0:
        return 0
    return float('%.*g' % (sig, v))


KIND_TEXT = {'X': 'potential exogenous (no equation)', 'Q': 'equation differs between A and B', 'F': 'add-factor series', 'A': 'equation, mostly add-factor',
             'E': 'explained by its equation', 'N': 'equation not evaluable', '-': ''}


def _esc(s):
    return (s.replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;').replace('"', '&quot;'))
