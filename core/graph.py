"""Supply-network dependency graph over (part, site) nodes.

Edges point from the consuming node to the supplying node — a parent assembly to
its components, a destination site to its transfer source — so a topological
order visits consumers before suppliers, which is exactly the order MRP needs:
a node's dependent demand is fully known by the time it is computed.

The same edges drive incremental recompute: changing a node can only affect what
lies downstream of it, so the dirty set never has to grow upstream.
"""


class Graph:
    def __init__(self):
        self.nodes = []
        self.index = {}
        self.edges_down = {}
        self.edges_up = {}
        self.topo = []
        self.topo_rank = {}
        self.cycles = []

    # ---------- construction ----------

    @staticmethod
    def build(sc):
        g = Graph()
        part_rows = sc.rows("Part")
        for idx in part_rows:
            nid = sc.get("Part", idx, "id")
            if nid is None or nid in g.index:
                continue
            g.index[nid] = len(g.nodes)
            g.nodes.append(nid)
        g.edges_down = {n: [] for n in g.nodes}
        g.edges_up = {n: [] for n in g.nodes}

        def link(a, b):
            if a == b or a not in g.edges_down or b not in g.edges_down:
                return
            if b not in g.edges_down[a]:
                g.edges_down[a].append(b)
                g.edges_up[b].append(a)

        for idx in sc.rows("BillOfMaterial"):
            parent = (f'{sc.get("BillOfMaterial", idx, "AssemblyName")}@'
                      f'{sc.get("BillOfMaterial", idx, "AssemblySiteValue")}')
            comp = (f'{sc.get("BillOfMaterial", idx, "ComponentName")}@'
                    f'{sc.get("BillOfMaterial", idx, "ComponentSiteValue")}')
            link(parent, comp)

        for idx in sc.rows("PartSource"):
            if sc.get("PartSource", idx, "Type") != "Transfer":
                continue
            src_site = sc.get("PartSource", idx, "TransferPartSite")
            if not src_site:
                continue
            part = sc.get("PartSource", idx, "PartName")
            tp = sc.get("PartSource", idx, "TransferPartName") or part
            link(f"{part}@{sc.get('PartSource', idx, 'Site')}", f"{tp}@{src_site}")

        g._toposort()
        return g

    def _toposort(self):
        WHITE, GRAY, BLACK = 0, 1, 2
        color = {n: WHITE for n in self.nodes}
        order = []
        for root in self.nodes:
            if color[root] != WHITE:
                continue
            stack = [(root, iter(self.edges_down[root]))]
            color[root] = GRAY
            while stack:
                node, it = stack[-1]
                advanced = False
                for nxt in it:
                    c = color.get(nxt, BLACK)
                    if c == WHITE:
                        color[nxt] = GRAY
                        stack.append((nxt, iter(self.edges_down[nxt])))
                        advanced = True
                        break
                    if c == GRAY:
                        self.cycles.append((node, nxt))   # back edge: skip
                if not advanced:
                    color[node] = BLACK
                    order.append(node)
                    stack.pop()
        order.reverse()                      # reverse postorder == topological
        self.topo = order
        self.topo_rank = {n: i for i, n in enumerate(order)}

    # ---------- queries ----------

    def descendants(self, seeds):
        out = set()
        stack = [s for s in seeds if s in self.edges_down]
        while stack:
            n = stack.pop()
            for m in self.edges_down[n]:
                if m not in out:
                    out.add(m)
                    stack.append(m)
        return out

    def topo_subset(self, nodes):
        want = set(nodes)
        return [n for n in self.topo if n in want]

    def stats(self):
        return {
            "nodes": len(self.nodes),
            "edges": sum(len(v) for v in self.edges_down.values()),
            "cycles_skipped": len(self.cycles),
        }
