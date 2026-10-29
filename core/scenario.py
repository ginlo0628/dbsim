"""Scenario tree with copy-on-write deltas.

A scenario stores only what it changed: an overlay keyed by (table, col) holding
{row_idx: value}, plus the rows it inserted and deleted. Reads walk the parent
chain and fall through to the base store, so branching is O(1) in both time and
memory regardless of how large the underlying data set is.

This is the same semantics as Kinaxis' Version Number List without the version
chains, the 8192-version cap or the on-disk overlay — none of which a single
tenant at this scale needs.
"""
import sys
from itertools import count

_MISS = object()

# Columns whose value participates in how rows are indexed by the engine.
# Changing one of these invalidates the planner's row indexes.
KEY_COLS = frozenset({
    "PartName", "Site", "AssemblyName", "AssemblySiteValue",
    "ComponentName", "ComponentSiteValue", "TransferPartName",
    "TransferPartSite", "Type", "Priority", "Name", "PartSite", "OrderType",
    "DemandType",
    # section 63.4: OnHand.ExpiryDate / ScheduledReceipt.ExpiryDate are lot
    # layers of the FEFO netting; an edit bumps the structural epoch
    "ExpiryDate",
})

# These two tables feed the forecast/ceiling cache rather than the structural
# row indexes, and they are small. Editing them gets its own epoch so that a
# customer-demand tweak does not force a rebuild of the 100k-row BOM indexes,
# and conversely a Demand.qty tweak does not invalidate the forecast.
FORECAST_TABLES = frozenset({"ForecastDetail", "ProductToEDPart"})

# Control rows decide how the engine behaves. They are a few hundred rows at
# most, so they ride the same light epoch rather than invalidating the big
# structural indexes. The set is the knob registry's (CONTRACTS.md section 61.3).
CONTROL_TABLES = frozenset({"PartType", "DemandType", "BOMType",
                            "ForecastCategory", "ConversionPolicy", "ProductGroup",
                            "OrderPolicy", "SupplyType", "SupplyStatus",
                            "SafetyStockPolicy", "OrderPriority", "GlobalSetting",
                            # section 63 (v16): capacity and substitution types
                            "ConstraintType", "AlternatePartType", "SubstituteGroupType",
                            # section 69 (v19): BOP split policy and site-type map
                            "BopPolicy", "SiteMap",
                            # section 64.5 (v17): the multi-level search rule a Part names
                            "MultiLevelSearchRule",
                            # section 74: what an AttributeMap rule is used for
                            "AttributeMapType"})

# §63 / §64: decisions as data. The global passes (capacity, substitution,
# allocation, multi-level search) write their decisions as rows of these
# PLANNING tables; the node passes read them as input. Every scenario holds
# ONLY ITS OWN decision rows (``rows()`` never shows a parent's), they are
# rewritten on every plan, never committed, and ride their own epoch
# (``depoch``) so rewriting them refreshes nothing but the decision index.
DECISION_TABLES = frozenset({"ConstraintDeferral", "SubstitutionDecision",
                             "AllocationDecision", "MlsDecision"})

# Demand-conversion tables (§55). They never feed the dependency graph, so an
# edit only has to refresh the light caches, never the structural indexes.
PLANNING_TABLES = frozenset({"CustomerDemand", "DemandAllocation",
                             "SNPtoJDPtoCASDP", "YieldValue"}) | DECISION_TABLES

# §62.4: the lookup tables the wave-1 knobs read (working-day calendars and
# time-phased lead times) are built in engine.mrp._attach_light and ride the
# same light epoch; an edit refreshes them without touching the row indexes.
# §63 adds the capacity and substitution master tables.
LOOKUP_TABLES = frozenset({"Calendar", "SNPTimePhasedLeadTimeValue",
                           "Constraint", "ConstraintAvailable", "SourceConstraint",
                           "AlternatePart", "SubstituteGroup",
                           # section 64.3: customer allotments (read by the allocation pass)
                           "Allotment",
                           # section 74: attribute rules (read by the shape / net passes)
                           "AttributeMap"})

LIGHT_TABLES = FORECAST_TABLES | CONTROL_TABLES | PLANNING_TABLES | LOOKUP_TABLES

# §60.1: Part.ProductGroup1 decides which ProductGroup profile a node reads,
# and the profile can filter the forecast conversion, so a what-if edit of it
# refreshes the light (forecast / control) caches without touching the
# structural indexes.
GROUP_COLS = frozenset({("Part", "ProductGroup1")})

_sid_seq = count(1)


def advance_sid_seq(sids):
    """Move the sid counter past every numeric sid in `sids`, so a branch made
    after a restore never reuses a restored id. Burns one number; gaps are fine."""
    global _sid_seq
    top = 0
    for s in sids:
        if isinstance(s, str) and len(s) > 1 and s[0] == "s" and s[1:].isdigit():
            top = max(top, int(s[1:]))
    cur = next(_sid_seq)
    _sid_seq = count(max(cur, top + 1))


def _node_key(part, site):
    return f"{part}@{site}"


class Scenario:
    def __init__(self, store, name="Enterprise Data", parent=None, sid=None, owner=""):
        self.store = store
        self.name = name
        self.owner = owner
        self.parent = parent
        self.sid = sid or ("s0" if parent is None else f"s{next(_sid_seq)}")
        self.overlay = {}          # (table, col) -> {idx: value}
        self.added = {}            # table -> [idx]
        self.deleted = {}          # table -> {idx}
        self.children = []
        self.epoch = 0             # bumped on structural change
        self.fepoch = 0            # bumped on CustomerDemand / ProductMap change
        self.depoch = 0            # §63: bumped when this scenario's decision rows change
        self._added_ids = {}       # table -> {id: idx}
        self._rows_cache = {}
        # §73: the master-data version this scenario reads. A refresh pins
        # the old values into the overlay (pin_cells marks them as pins, not
        # edits), hides the rows it added (pin_hidden, also in `deleted`) and
        # keeps the rows it deleted (pin_kept), until the owner updates.
        self.base_ver = 0
        self.pin_cells = set()     # {(table, col, idx)}
        self.pin_hidden = {}       # table -> {idx}
        self.pin_kept = {}         # table -> {idx}
        if parent is not None:
            parent.children.append(self)

    # ---------- identity ----------

    def chain(self):
        sc, out = self, []
        while sc is not None:
            out.append(sc)
            sc = sc.parent
        return out

    def chain_epoch(self):
        return tuple(sc.epoch for sc in self.chain())

    def chain_fepoch(self):
        return tuple(sc.fepoch for sc in self.chain())

    # ---------- §63 decisions as data ----------

    def decision_rows(self, table):
        """Row indices of this scenario's own decision rows (never a parent's)."""
        return list(self.added.get(table, ()))

    def set_decisions(self, table, rows):
        """Replace this scenario's decision rows of ``table`` with ``rows``
        (dicts). Returns True when anything changed; an identical set is a
        no-op so a plan that reaches the same decisions bumps nothing. The
        rows live in the overlay like any inserted row (so ``get`` /
        ``row_dict`` / the data browser read them unchanged) but are excluded
        from the scenario's delta statistics, ``touched_nodes`` and
        ``commit``: a parent recomputes its own decisions."""
        t = self.store.tables[table]
        cols = t.colnames
        old_idxs = self.added.get(table, [])
        old = [tuple(self.get(table, i, c) for c in cols) for i in old_idxs]
        new = [tuple(r.get(c) for c in cols) for r in rows]
        if old == new:
            return False
        for i in old_idxs:
            for c in cols:
                d = self.overlay.get((table, c))
                if d is not None:
                    d.pop(i, None)
        for c in cols:
            if (table, c) in self.overlay and not self.overlay[(table, c)]:
                del self.overlay[(table, c)]
        self._added_ids.pop(table, None)
        idxs = []
        for r in rows:
            idx = t.alloc_idx()
            for c in cols:
                self.overlay.setdefault((table, c), {})[idx] = r.get(c)
            idxs.append(idx)
            key = r.get("id")
            if key is not None:
                self._added_ids.setdefault(table, {})[key] = idx
        if idxs:
            self.added[table] = idxs
        else:
            self.added.pop(table, None)
        self.depoch += 1
        self._rows_cache.clear()
        return True

    def copy_decisions_from(self, other):
        """Take over ``other``'s decision rows (a branch starting from its
        parent's warm plan starts from the parent's decisions too)."""
        for table in DECISION_TABLES:
            if not self.has_table(table):
                continue
            cols = self.store.tables[table].colnames
            rows = [{c: other.get(table, i, c) for c in cols} for i in other.decision_rows(table)]
            self.set_decisions(table, rows)

    def root(self):
        sc = self
        while sc.parent is not None:
            sc = sc.parent
        return sc

    def _bump(self):
        self.epoch += 1
        self._rows_cache.clear()
        for ch in self.children:
            ch._invalidate_down()

    def _bump_forecast(self):
        self.fepoch += 1
        self._rows_cache.clear()
        for ch in self.children:
            ch._invalidate_down()

    def _invalidate_down(self):
        self._rows_cache.clear()
        for ch in self.children:
            ch._invalidate_down()

    # ---------- read / write ----------

    def get(self, table, idx, col):
        key = (table, col)
        sc = self
        while sc is not None:
            d = sc.overlay.get(key)
            if d is not None:
                v = d.get(idx, _MISS)
                if v is not _MISS:
                    return v
            sc = sc.parent
        t = self.store.tables[table]
        if idx < t.n:
            return t.cols[col][idx]
        return None

    def set(self, table, idx, col, val):
        # Writing a column that does not exist used to be silently accepted:
        # the cell went into the overlay, nothing ever read it, and any test
        # built on that write passed vacuously. A schema migration is exactly
        # when that bites, so an unknown column is an error.
        t = self.store.tables.get(table)
        if t is None:
            raise KeyError(f"unknown table {table!r}")
        if col not in t.cols:
            raise KeyError(f"{table} has no column {col!r}")
        self.overlay.setdefault((table, col), {})[idx] = val
        self.pin_cells.discard((table, col, idx))   # §73: an edit is mine, not a pin
        if table in LIGHT_TABLES or (table, col) in GROUP_COLS:
            self._bump_forecast()
        elif col in KEY_COLS:
            self._bump()

    def unset(self, table, idx, col):
        """Drop this scenario's own override of one cell, so the parent's value
        shows through again. Returns False when there was no override. Bumps
        the same epochs set() would, because readers cache by epoch."""
        key = (table, col)
        d = self.overlay.get(key)
        if d is None or idx not in d:
            return False
        del d[idx]
        if not d:
            del self.overlay[key]
        self.pin_cells.discard((table, col, idx))
        if table in LIGHT_TABLES or (table, col) in GROUP_COLS:
            self._bump_forecast()
        elif col in KEY_COLS:
            self._bump()
        return True

    def insert(self, table, row):
        t = self.store.tables[table]
        idx = t.alloc_idx()
        for c in t.colnames:
            self.overlay.setdefault((table, c), {})[idx] = row.get(c)
        self.added.setdefault(table, []).append(idx)
        key = row.get("id")
        if key is not None:
            self._added_ids.setdefault(table, {})[key] = idx
        if table in LIGHT_TABLES:
            self._bump_forecast()
        else:
            self._bump()
        return idx

    def delete(self, table, idx):
        self.deleted.setdefault(table, set()).add(idx)
        if table in LIGHT_TABLES:
            self._bump_forecast()
        else:
            self._bump()

    def has_table(self, table):
        return table in self.store.tables

    def rows(self, table):
        ce = (self.chain_epoch(), self.chain_fepoch(), self.depoch)
        hit = self._rows_cache.get(table)
        if hit is not None and hit[0] == ce:
            return hit[1]
        t = self.store.tables[table]
        if table in DECISION_TABLES:
            # §63: a scenario sees only the decisions of its own plan
            dead = self.deleted.get(table, set())
            out = [i for i in sorted(self.added.get(table, ())) if i not in dead]
            self._rows_cache[table] = (ce, out)
            return out
        extra, dead = [], set()
        for sc in reversed(self.chain()):          # root -> self
            extra.extend(sc.added.get(table, ()))
            dead |= sc.deleted.get(table, set())
            dead -= sc.pin_kept.get(table, set())  # §73: a stale branch still sees rows the base dropped
        out = [i for i in range(t.n) if i not in dead]
        out.extend(i for i in sorted(extra) if i not in dead)
        self._rows_cache[table] = (ce, out)
        return out

    def row_dict(self, table, idx):
        t = self.store.tables[table]
        return {c: self.get(table, idx, c) for c in t.colnames}

    def idx_of(self, table, key):
        for sc in self.chain():
            m = sc._added_ids.get(table)
            if m and key in m:
                return m[key]
        return self.store.tables[table].idx_of(key)

    # ---------- branching ----------

    def branch(self, name, owner="", sid=None):
        """New child; `sid` lets a restore recreate a scenario under its
        original id (callers then advance_sid_seq so fresh ids never collide)."""
        return Scenario(self.store, name=name, parent=self, owner=owner, sid=sid)

    def descendants(self):
        """Every scenario below this one, breadth-first."""
        out, queue = [], list(self.children)
        while queue:
            sc = queue.pop(0)
            out.append(sc)
            queue.extend(sc.children)
        return out

    def commit(self):
        if self.parent is None:
            raise ValueError("base scenario cannot be committed")
        p = self.parent
        cells = 0
        for key, d in self.overlay.items():
            if key[0] in DECISION_TABLES:
                continue                       # §63: decisions are never committed
            if self.pin_cells:                     # §73: pins are the old base, never an edit
                d = {i: v for i, v in d.items() if (key[0], key[1], i) not in self.pin_cells}
                if not d:
                    continue
            cells += len(d)
            p.overlay.setdefault(key, {}).update(d)
        nrows = 0
        for table, idxs in self.added.items():
            if table in DECISION_TABLES:
                continue
            p.added.setdefault(table, []).extend(idxs)
            nrows += len(idxs)
        for table, m in self._added_ids.items():
            if table in DECISION_TABLES:
                continue
            p._added_ids.setdefault(table, {}).update(m)
        for table, s in self.deleted.items():
            if table in DECISION_TABLES:
                continue
            s = s - self.pin_hidden.get(table, set())
            if not s:
                continue
            p.deleted.setdefault(table, set()).update(s)
            nrows += len(s)
        self.overlay, self.added, self.deleted, self._added_ids = {}, {}, {}, {}
        self.pin_cells, self.pin_hidden, self.pin_kept = set(), {}, {}
        self._rows_cache.clear()
        p._bump()
        p._bump_forecast()
        return {"cells": cells, "rows": nrows}

    def discard(self):
        if self.parent is not None and self in self.parent.children:
            self.parent.children.remove(self)
        self.overlay, self.added, self.deleted, self._added_ids = {}, {}, {}, {}
        self.pin_cells, self.pin_hidden, self.pin_kept = set(), {}, {}
        self._rows_cache.clear()

    # ---------- §73 master-data pins ----------

    def apply_pins(self, pins):
        """Pin this scenario to the base version it reads: ``pins`` is
        master.pins_between(...) -- old values go into the overlay where the
        scenario has no edit of its own, rows the base added since are hidden,
        rows it deleted are kept. The scenario's visible data does not change,
        so nothing is replanned here. Returns (cells, hidden, kept) counts."""
        n_c = n_h = n_k = 0
        for (table, idx, col), (old, _new) in pins.get("cells", {}).items():
            if table not in self.store.tables or col not in self.store.tables[table].cols:
                continue
            d = self.overlay.setdefault((table, col), {})
            if idx in d:
                continue                           # my own edit wins (a conflict until I update)
            d[idx] = old
            self.pin_cells.add((table, col, idx))
            n_c += 1
        for table, idxs in pins.get("hidden", {}).items():
            if table not in self.store.tables:
                continue
            for idx in idxs:
                self.deleted.setdefault(table, set()).add(idx)
                self.pin_hidden.setdefault(table, set()).add(idx)
                n_h += 1
        for table, idxs in pins.get("kept", {}).items():
            if table not in self.store.tables:
                continue
            for idx in idxs:
                if idx in self.deleted.get(table, ()):
                    continue                       # I deleted it myself: stays deleted
                self.pin_kept.setdefault(table, set()).add(idx)
                n_k += 1
        self._rows_cache.clear()
        for ch in self.children:
            ch._invalidate_down()
        return n_c, n_h, n_k

    def drop_pins(self, theirs=()):
        """Update to the current base: every pin goes (the base shows
        through), hidden rows reappear, kept rows are gone again, and the
        cells in ``theirs`` (my edits the owner resolved as 'theirs') are
        unset too. Bumps both epochs. Returns the (table, idx) rows touched."""
        rows = set()
        for (table, col, idx) in list(self.pin_cells):
            d = self.overlay.get((table, col))
            if d is not None:
                d.pop(idx, None)
                if not d:
                    del self.overlay[(table, col)]
            rows.add((table, idx))
        self.pin_cells = set()
        for (table, col, idx) in theirs:
            d = self.overlay.get((table, col))
            if d is not None and idx in d:
                del d[idx]
                if not d:
                    del self.overlay[(table, col)]
                rows.add((table, idx))
        for table, idxs in self.pin_hidden.items():
            dead = self.deleted.get(table)
            for idx in idxs:
                if dead is not None:
                    dead.discard(idx)
                rows.add((table, idx))
            if dead is not None and not dead:
                del self.deleted[table]
        self.pin_hidden = {}
        for table, idxs in self.pin_kept.items():
            for idx in idxs:
                rows.add((table, idx))
        self.pin_kept = {}
        self._bump()
        self._bump_forecast()
        return rows

    # ---------- stats ----------

    def delta_cells(self):
        n = sum(len(d) for key, d in self.overlay.items() if key[0] not in DECISION_TABLES)
        return n - len(self.pin_cells)

    def mem_bytes(self):
        total = sys.getsizeof(self.overlay)
        for key, d in self.overlay.items():
            if key[0] in DECISION_TABLES:
                continue
            total += sys.getsizeof(key) + sys.getsizeof(d)
            for v in d.values():
                total += sys.getsizeof(v)
        for s in self.added.values():
            total += sys.getsizeof(s)
        for s in self.deleted.values():
            total += sys.getsizeof(s)
        return total

    def node_key_for(self, table, idx):
        if table == "Part":
            return self.get("Part", idx, "id")
        if table == "BillOfMaterial":
            return _node_key(self.get(table, idx, "AssemblyName"),
                             self.get(table, idx, "AssemblySiteValue"))
        if table in ("IndependentDemand", "ScheduledReceipt", "PartSource",
                     "OnHand", "YieldValue", "SNPTimePhasedLeadTimeValue",
                     "SourceConstraint", "Allotment"):
            return _node_key(self.get(table, idx, "PartName"),
                             self.get(table, idx, "Site"))
        if table == "AlternatePart":
            return _node_key(self.get(table, idx, "PrimaryPartName"),
                             self.get(table, idx, "PrimaryPartSite"))
        if table in ("ConstraintDeferral", "AllocationDecision", "MlsDecision"):
            return self.get(table, idx, "node")
        if table == "SubstitutionDecision":
            return self.get(table, idx, "from_node")
        if table == "ForecastDetail":
            return _node_key(self.get(table, idx, "PartName"),
                             self.get(table, idx, "PartSite"))
        if table == "ProductToEDPart":
            return _node_key(self.get(table, idx, "EDPartName"),
                             self.get(table, idx, "EDPartSite"))
        return None

    def touched_control(self):
        """True when this scenario changed a control row -- or (§62.4) a
        Calendar / Site row, which steers the lead-time arithmetic of whole
        classes of nodes the same way.

        Such rows apply across many nodes at once, so they cannot be mapped
        to a single node key; callers must widen the dirty set instead.
        """
        wide = CONTROL_TABLES | LOOKUP_TABLES | {"Site"}
        for (table, _col) in self.overlay:
            if table in wide:
                return True
        return any(t in wide for t in self.added) or \
            any(t in wide for t in self.deleted)

    def _row_nodes(self, table, idx, view):
        """Node keys one row touches, as seen through `view` (self or an
        ancestor). A BOM row touches both its assembly and its component; an
        AlternatePart row (§63.2) both its primary and its substitute."""
        out = set()
        if table in DECISION_TABLES:
            return out                         # §63: engine output, not an edit
        k = view.node_key_for(table, idx)
        if k and "None" not in k.split("@"):
            out.add(k)
        if table == "BillOfMaterial":
            comp = view.get(table, idx, "ComponentName")
            site = view.get(table, idx, "ComponentSiteValue")
            if comp is not None and site is not None:
                out.add(_node_key(comp, site))
        elif table == "AlternatePart":
            sub = view.get(table, idx, "SubstitutePartName")
            site = view.get(table, idx, "SubstitutePartSite")
            if sub is not None and site is not None:
                out.add(_node_key(sub, site))
        return out

    def touched_nodes(self):
        """Nodes this scenario's edits touch -- as the scenario sees them AND
        as its parent sees them.

        A key-column edit (IndependentDemand.PartName, BOM ComponentName, ...)
        moves a row from one node to another. The child's view yields the new
        home; only the parent's view still knows the old one, and on commit the
        old home has to be replanned too or it keeps a demand it no longer has.
        """
        views = [self] + ([self.parent] if self.parent is not None else [])
        out = set()
        seen = set()
        for (table, _col), d in self.overlay.items():
            if table in DECISION_TABLES:
                continue
            for idx in d:
                if (table, idx) in seen:
                    continue
                seen.add((table, idx))
                for v in views:
                    out |= self._row_nodes(table, idx, v)
        for table, s in self.deleted.items():
            if table in DECISION_TABLES:
                continue
            for idx in s:
                for v in views:
                    out |= self._row_nodes(table, idx, v)
        return out

    def info(self):
        return {
            "sid": self.sid,
            "name": self.name,
            "owner": self.owner,
            "parent": self.parent.sid if self.parent else None,
            "delta_cells": self.delta_cells(),
            "mem_kb": round(self.mem_bytes() / 1024, 2),
            "children": [c.sid for c in self.children],
            "base_ver": self.base_ver,
            "pinned_cells": len(self.pin_cells),
        }

    def __repr__(self):
        return f"<Scenario {self.sid} {self.name!r} cells={self.delta_cells()}>"
