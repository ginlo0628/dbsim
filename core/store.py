"""In-memory columnar store: the base (committed) data layer.

One Table == one dict of parallel column lists indexed by an integer row index.
Scenario deltas never touch these lists; they overlay values by (table, col, idx).
Row indices above ``Table.n`` belong to scenario-inserted rows and live only in
a scenario's overlay, which is why ``alloc_idx`` hands out indices past the end.
"""
import sys


class Table:
    __slots__ = ("name", "cols", "colnames", "n", "next_idx", "id_index", "store")

    def __init__(self, name, colnames, store=None):
        self.name = name
        self.store = store
        self.colnames = list(colnames)
        self.cols = {c: [] for c in self.colnames}
        self.n = 0
        self.next_idx = 0
        self.id_index = {}

    def append(self, row):
        for c in self.colnames:
            self.cols[c].append(row.get(c))
        idx = self.n
        self.n += 1
        self.next_idx = self.n
        key = row.get("id")
        if key is not None:
            self.id_index[key] = idx
        return idx

    def alloc_idx(self):
        """Reserve a row index for a scenario-local insert.

        Indices come from the store-wide counter so that any index above the
        committed range is unique across every table — a scenario-inserted row
        can never be mistaken for a base row of a different table.
        """
        if self.store is not None:
            return self.store.alloc_idx()
        i = self.next_idx
        self.next_idx += 1
        return i

    def get(self, idx, col):
        if idx < self.n:
            return self.cols[col][idx]
        return None

    def set(self, idx, col, val):
        if idx < self.n:
            self.cols[col][idx] = val

    def idx_of(self, key):
        return self.id_index.get(key)

    def key_of(self, idx):
        return self.get(idx, "id")

    def rows(self):
        return range(self.n)

    def mem_bytes(self):
        total = sys.getsizeof(self.cols) + sys.getsizeof(self.id_index)
        for c in self.colnames:
            lst = self.cols[c]
            total += sys.getsizeof(lst)
            # sample rather than walk every cell on large tables
            step = max(1, len(lst) // 500)
            sampled = lst[::step]
            if sampled:
                avg = sum(sys.getsizeof(v) for v in sampled) / len(sampled)
                total += int(avg * len(lst))
        total += sum(sys.getsizeof(k) + 56 for k in self.id_index)
        return total

    def __repr__(self):
        return f"<Table {self.name} n={self.n} cols={len(self.colnames)}>"


INSERT_BASE = 1_000_000


class Store:
    def __init__(self):
        self.tables = {}
        self._next_idx = None

    def alloc_idx(self):
        if self._next_idx is None:
            self._next_idx = max([INSERT_BASE] + [t.n for t in self.tables.values()]) + 1
        i = self._next_idx
        self._next_idx += 1
        return i

    def add_table(self, name, cols):
        t = Table(name, cols, store=self)
        self.tables[name] = t
        return t

    def table(self, name):
        return self.tables[name]

    def table_names(self):
        return list(self.tables)

    def counts(self):
        return {n: t.n for n, t in self.tables.items()}

    def mem_bytes(self):
        return sum(t.mem_bytes() for t in self.tables.values())

    def clear(self):
        self.tables = {}
