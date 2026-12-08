"""Graph algorithms on the equation network: loops (strongly connected components), layers,
communities (Louvain) and the group tree used by the maps."""
import re
from collections import Counter, defaultdict


def _louvain(n, edges, gamma=1.0):
    """Louvain community detection (modularity), deterministic. edges: (i, j, w) undirected, i != j.
    Returns a community label per node 0..n-1."""
    adj = [dict() for _ in range(n)]
    for i, j, w in edges:
        if i != j:
            adj[i][j] = adj[i].get(j, 0.0) + w
            adj[j][i] = adj[j].get(i, 0.0) + w
    loops = [0.0] * n
    labels = list(range(n))
    for _level in range(12):
        k = [sum(a.values()) + loops[i] for i, a in enumerate(adj)]
        m2 = sum(k)
        if m2 <= 0:
            break
        comm, tot, improved = list(range(len(adj))), k[:], False
        for _pass in range(25):
            moved = False
            for i in range(len(adj)):
                ci, ki = comm[i], k[i]
                wc = {}
                for j, w in adj[i].items():
                    cj = comm[j]
                    wc[cj] = wc.get(cj, 0.0) + w
                tot[ci] -= ki
                best, bg = ci, wc.get(ci, 0.0) - gamma * tot[ci] * ki / m2
                for c, w in wc.items():
                    g = w - gamma * tot[c] * ki / m2
                    if g > bg + 1e-12:
                        best, bg = c, g
                tot[best] += ki
                if best != ci:
                    comm[i], moved, improved = best, True, True
            if not moved:
                break
        if not improved:
            break
        ids = {c: x for x, c in enumerate(sorted(set(comm)))}
        comm = [ids[c] for c in comm]
        labels = [comm[l] for l in labels]
        nadj, nloops = [dict() for _ in ids], [0.0] * len(ids)
        for i, a in enumerate(adj):
            ci = comm[i]
            nloops[ci] += loops[i]
            for j, w in a.items():
                cj = comm[j]
                if ci == cj:
                    nloops[ci] += w
                else:
                    nadj[ci][cj] = nadj[ci].get(cj, 0.0) + w
        adj, loops = nadj, nloops
    ids = {c: x for x, c in enumerate(sorted(set(labels)))}
    return [ids[c] for c in labels]


def _min_cover(cut):
    """Minimum vertex cover of a bipartite set of links (inside u, outside v), by Konig's theorem:
    the fewest variables that every link between a group and the rest passes through."""
    left = sorted({u for u, _ in cut})
    nb = defaultdict(list)
    for u, v in cut:
        nb[u].append(v)
    mate_l, mate_r = {}, {}
    for u in left:                                   # Kuhn's algorithm, iterative augmenting paths
        seen, stack, parent = {u}, [(u, iter(nb[u]))], {}
        found = None
        while stack and found is None:
            x, it = stack[-1]
            for v in it:
                if v in parent:
                    continue
                parent[v] = x
                if v not in mate_r:
                    found = v
                    break
                y = mate_r[v]
                if y not in seen:
                    seen.add(y)
                    stack.append((y, iter(nb[y])))
                    break
            else:
                stack.pop()
        if found is not None:
            v = found
            while True:
                x = parent[v]
                nxt = mate_l.get(x)
                mate_l[x], mate_r[v] = v, x
                if x == u:
                    break
                v = nxt
    zl, zr = set(), set()
    q = [u for u in left if u not in mate_l]
    zl.update(q)
    while q:
        x = q.pop()
        for v in nb[x]:
            if v not in zr and mate_l.get(x) != v:
                zr.add(v)
                y = mate_r.get(v)
                if y is not None and y not in zl:
                    zl.add(y)
                    q.append(y)
    return sorted(set(left) - zl) + sorted(zr)


def compute_groups(nodes, par, geo=None, boxes=40, by_geo=False, desc=None):
    """Split the equation graph into a tree of groups, so that no view shows more than `boxes` boxes.
    Each split uses Louvain community detection (dense inside, loose links to the rest), with its
    resolution tuned to give 2 .. ~2/3 boxes parts; too many parts are grouped again; a set with no
    structure is cut along the order of its equations. A group with at most `boxes` variables is a leaf.
    Every group gets its key variables: the fewest variables all links between it and the rest of the
    model pass through (minimum vertex cover of its boundary links).
    nodes: names; par: list of parent index lists. Returns {'tree': [...top groups...], 'boxes': boxes}."""
    n = len(nodes)
    boxes = max(8, int(boxes))
    maxp = max(2, boxes * 2 // 3)
    und = set()
    for v, ps in enumerate(par):
        for u in ps:
            if u != v:
                und.add((u, v) if u < v else (v, u))
    nbr = [[] for _ in range(n)]
    for a, b in und:
        nbr[a].append(b)
        nbr[b].append(a)
    order = {}
    for x, c in enumerate(_scc_order(list(range(n)), {v: par[v] for v in range(n)})):
        for v in c:
            order[v] = x

    def fam(i):                                                # concept family: geography and numbers removed
        n = nodes[i]
        g = geo(n) if geo else ''
        st = n[:-(len(g) + 1)] if g else n
        return re.sub(r'\d+$', '', st) or st

    def dfam(i):                                               # the same from the description, if any
        d = (desc(nodes[i]) if desc else '') or ''
        g = geo(nodes[i]) if geo else ''
        if g:
            d = re.sub(r'[\s,;:(\-]*%s\)?\s*$' % re.escape(g), '', d, flags=re.I)
        return re.sub(r'\s*\d+\s*$', '', d).strip(' ,;:-')

    def label(mem, pgeo=None):
        """What is in the group: its main concepts, then its regions, e.g. 'FEMP, FOUT · ICA',
        'House price index · 13 regions', 'FY · IUSA + 50 regions'. Returns (label, geography part)."""
        n = len(mem)
        gpart = ''
        if geo:
            c = Counter(geo(nodes[i]) for i in mem)
            codes = [g for g in c if g]
            g1, k1 = c.most_common(1)[0]
            if g1 and k1 >= 0.6 * n:
                gpart = g1
            elif codes:
                top, cov = [], 0
                for g2, k2 in c.most_common(3):
                    if not g2:
                        break
                    top.append(g2)
                    cov += k2
                    if cov >= 0.8 * n:
                        break
                if top and cov >= 0.8 * n:
                    gpart = ' + '.join(top)
                else:
                    big = [g for g, k in c.most_common(1) if g and k >= 0.2 * n]
                    gpart = ('%s + %d regions' % (big[0], len(codes) - 1)) if big else '%d regions' % len(codes)
        fc = Counter(fam(i) for i in mem)
        fams, cov = [], 0
        for f, k in fc.most_common(3):
            fams.append(f)
            cov += k
            if cov >= 0.7 * n:
                break

        def fname(f):
            if desc:
                ds = Counter(dfam(i) for i in mem if fam(i) == f)
                d, k = ds.most_common(1)[0]
                if d and k >= 0.5 * sum(ds.values()):
                    return d
            return f
        if cov >= 0.7 * n:
            cpart = ', '.join(fname(f) for f in fams)
        else:
            cpart = '%d concepts: %s, …' % (len(fc), ', '.join(fname(f) for f in fams[:2]))
        if len(cpart) > 44:
            cpart = cpart[:42].rstrip(', ') + '…'
        show_g = gpart and gpart != pgeo
        return (cpart + (' · ' + gpart if show_g else '')), gpart

    def keys_of(mem):
        ms = set(mem)
        cut = [(a, b) for a in mem for b in nbr[a] if b not in ms]
        if not cut:
            return []
        k_in, k_out = _min_cover(cut), _min_cover([(b, a) for a, b in cut])
        return k_out if len(k_out) <= len(k_in) else k_in

    def louvain_parts(members, gamma):
        pos = {v: x for x, v in enumerate(members)}
        e = [(pos[a], pos[b], 1.0) for a in members for b in nbr[a] if b in pos and a < b]
        lab = _louvain(len(members), e, gamma)
        out = defaultdict(list)
        for x, v in enumerate(members):
            out[lab[x]].append(v)
        return list(out.values())

    def chunk(items, k, size=lambda x: 1):
        """k bins, consecutive in the order given, of about equal total size."""
        tot = sum(size(x) for x in items)
        bins, cur, acc = [], [], 0
        for x in items:
            cur.append(x)
            acc += size(x)
            if acc >= tot * (len(bins) + 1) / k and len(bins) < k - 1:
                bins.append(cur)
                cur = []
        if cur:
            bins.append(cur)
        return bins

    def regroup(parts):
        """Too many parts: bundle parts that hang off the same neighbouring parts; then cut into blocks."""
        where = {}
        for x, m in enumerate(parts):
            for v in m:
                where[v] = x
        sig = defaultdict(list)
        for x, m in enumerate(parts):
            nb = frozenset(where[b] for a in m for b in nbr[a] if b in where and where[b] != x)
            sig[nb].append(x)
        groups = sorted(sig.values(), key=lambda xs: (-sum(len(parts[x]) for x in xs), xs[0]))
        if 1 < len(groups) <= maxp:
            return [sum((parts[x] for x in xs), []) for xs in groups]
        ps = sorted(parts, key=lambda m: min(order[v] for v in m))
        return [sum(b, []) for b in chunk(ps, maxp, size=len)]

    def split(members):
        best = None
        for g in (1.0, 2.0, 4.0, 8.0, 16.0, 32.0):            # tune the resolution: prefer balanced splits
            parts = louvain_parts(members, g)
            if len(parts) < 2:
                continue
            big = max(len(m) for m in parts) / len(members)
            if best is None or big < best[0] - 0.05:
                best = (big, parts)
            if big <= 0.5 or len(parts) > maxp:
                break
        parts = best[1] if best else []
        if len(parts) > maxp:
            parts = regroup(parts)
        if len(parts) < 2:                                     # no structure at all: cut along equation order
            ms = sorted(members, key=lambda v: (order[v], nodes[v]))
            parts = chunk(ms, min(maxp, max(2, -(-len(ms) // boxes))))
        return [sorted(m) for m in parts if m]

    def build(members, depth, pgeo=None):
        out, seen = [], Counter()
        for mem in sorted(split(members), key=lambda m: (-len(m), nodes[m[0]])):
            lab, gp = label(mem, pgeo)
            seen[lab] += 1
            if seen[lab] > 1:                                  # keep names in a view distinct
                lab = '%s (%d)' % (lab, seen[lab])
            node = {'m': mem, 'k': keys_of(mem), 'lab': lab}
            if len(mem) > boxes and depth < 30 and len(mem) < len(members):
                node['ch'] = build(mem, depth + 1, gp or pgeo)
            out.append(node)
        return out

    linked = [i for i in range(n) if nbr[i]]                   # variables with no links at all are left out
    if by_geo and geo and len(linked) > boxes:                 # --map-geo: split by geography first
        gl = {i: (geo(nodes[i]) or '') for i in linked}
        byg = defaultdict(list)
        for i in linked:
            byg[gl[i]].append(i)
        coded = sum(len(m) for g, m in byg.items() if g)
        if len([g for g in byg if g]) >= 3 and coded >= 0.5 * len(linked):
            users = defaultdict(set)                           # geography -> other geographies that use it
            for i in linked:
                for u in par[i]:
                    if u in gl and gl[u] != gl[i]:
                        users[gl[u]].add(gl[i])
            gs = sorted(byg)
            hubs = [g for g in gs if g == '' or len(users[g]) >= max(2, len(gs) / 3)]
            rest = [g for g in gs if g not in hubs]

            def gnode(g):
                mem = sorted(byg[g])
                node = {'m': mem, 'k': keys_of(mem), 'lab': g or '(no geography)'}
                if len(mem) > boxes:
                    node['ch'] = build(mem, 1, g)
                return node
            tree = [gnode(g) for g in hubs]
            room = max(2, maxp - len(tree))
            if len(rest) <= room:
                tree += [gnode(g) for g in rest]
            else:
                per = -(-len(rest) // (-(-len(rest) // maxp)))
                for b in range(0, len(rest), per):
                    blk = rest[b:b + per]
                    ch = [gnode(g) for g in blk]
                    mem = sorted(v for c in ch for v in c['m'])
                    tree.append({'m': mem, 'k': keys_of(mem), 'lab': '%s … %s (%d regions)' % (blk[0] or '-', blk[-1], len(blk)),
                                 'ch': ch})
            return {'tree': tree, 'boxes': boxes, 'by': 'geography'}
    tree = build(linked, 0) if len(linked) > boxes else (
        [{'m': linked, 'k': [], 'lab': 'whole model'}] if linked else [])
    return {'tree': tree, 'boxes': boxes}


def _scc_order(nodes, preds):
    """Strongly connected components of the graph (edges pred -> node), in dependency order."""
    idx, low, onst, st, comps, cnt = {}, {}, set(), [], [], [0]
    succ = defaultdict(list)
    for v in nodes:
        for u in preds.get(v, ()):
            if u in preds or u in nodes:
                succ[u].append(v)
    nodeset = set(nodes)
    for root in nodes:
        if root in idx:
            continue
        work = [(root, iter([w for w in preds.get(root, ()) if w in nodeset]))]
        idx[root] = low[root] = cnt[0]; cnt[0] += 1; st.append(root); onst.add(root)
        while work:
            v, it = work[-1]
            adv = False
            for w in it:
                if w not in idx:
                    idx[w] = low[w] = cnt[0]; cnt[0] += 1; st.append(w); onst.add(w)
                    work.append((w, iter([z for z in preds.get(w, ()) if z in nodeset])))
                    adv = True
                    break
                elif w in onst:
                    low[v] = min(low[v], idx[w])
            if adv:
                continue
            work.pop()
            if work:
                low[work[-1][0]] = min(low[work[-1][0]], low[v])
            if low[v] == idx[v]:
                c = []
                while True:
                    w = st.pop(); onst.discard(w); c.append(w)
                    if w == v:
                        break
                comps.append(c)
    return comps   # predecessors' components come first


def compute_layers(parents, area=None):
    """Longest chain of equations from each variable downstream ("layers it affects").
    parents: variable -> variables its equation uses (any lag). A loop counts as one layer, since inside
    a loop the longest chain is endless. Returns per variable:
      d    longest chain to any variable (0 = feeds nothing)
      da   longest chain that ends in `area` (None = cannot reach the area; 0 = in the area, feeds no other)
      nx / nxa   next variable on that chain;  lp  size of the loop it sits in (1 = no loop)."""
    nodes = set(parents)
    for ps in parents.values():
        nodes.update(ps)
    nodes = sorted(nodes)
    comps = _scc_order(nodes, parents)          # upstream components first
    comp = {}
    for ci, c in enumerate(comps):
        for n in c:
            comp[n] = ci
    out_edges = defaultdict(list)               # component -> [(u, v)] edges leaving it
    for v, ps in parents.items():
        cv = comp[v]
        for u in ps:
            if comp[u] != cv:
                out_edges[comp[u]].append((u, v))
    area = set(area or ())
    nc = len(comps)
    d, da, nx, nxa = [0] * nc, [None] * nc, [None] * nc, [None] * nc
    for ci in range(nc - 1, -1, -1):            # downstream components first
        if any(n in area for n in comps[ci]):
            da[ci] = 0
        for u, v in out_edges.get(ci, ()):
            cv = comp[v]
            if d[cv] + 1 > d[ci]:
                d[ci], nx[ci] = d[cv] + 1, (u, v)
            if da[cv] is not None and (da[ci] is None or da[cv] + 1 > da[ci]):
                da[ci], nxa[ci] = da[cv] + 1, (u, v)
    res = {}
    for n in nodes:
        ci = comp[n]
        res[n] = (d[ci], da[ci], nx[ci][1] if nx[ci] else None, nxa[ci][1] if nxa[ci] else None, len(comps[ci]))
    return res


def layer_chain(L, n, area=False, limit=60):
    """The longest chain from n as a list of names (loops shown by one member each)."""
    out, k = [n], 3 if area else 2
    while len(out) < limit:
        nxt = L.get(out[-1], (0, None, None, None, 1))[k]
        if not nxt or nxt in out:
            break
        out.append(nxt)
    return out
