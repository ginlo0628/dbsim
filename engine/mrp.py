"""Infinite-capacity MRP over the (part, site) network.

Per node: merge independent demand, dependent demand handed down by upstream
nodes, and scheduled receipts; run a projected balance in date order; raise a
lot-sized planned order whenever the balance drops below safety stock; offset
the release date by the lead time (clamped at today, recording lateness); then
explode the planned orders through the BOM to components and through Transfer
sources to the supplying site.

Visiting nodes in topological order guarantees every node's dependent demand is
complete before it is computed. engine/incremental.py reuses ``compute_node``
unchanged so that the incremental path is equivalent by construction.

v14 (CONTRACTS.md section 61.1): ``compute_node`` is the chain of the node
passes in ``engine/passes`` (prepare -> shape -> net -> explode); this module
keeps the indexes (Index, build_index, build_control, _attach_light,
get_index), the results (NodeResult, PlanResult) and ``plan``. ``lot_size``
lives in engine/passes/net.py and is re-exported here.
"""
from dataclasses import dataclass, field
from datetime import timedelta

from core.graph import Graph
from data.knobs import CONTROL_TABLE_NAMES
from data.registry import (PRODUCT_GROUP_DEFAULT_ID, PRODUCT_GROUP_DEFAULTS,
                           PRODUCT_GROUP_LIST_COLS, split_list)
from engine.passes import explode as _explode_pass
from engine.passes import global_
from engine.passes import net as _net_pass
from engine.passes import prepare as _prepare_pass
from engine.passes import shape as _shape_pass
from engine.passes.context import EPS, GAP_EXCEPTIONS, KIND_ORDER as _KIND_ORDER, TODAY, NodeContext  # noqa: F401
from engine.passes.context import num as _num, to_date as _d  # noqa: F401
from engine.passes.net import lot_size  # noqa: F401  (re-export, section 61.1)
from engine.passes.shape import receipt_counts  # noqa: F401  (re-export)

WHERE_USED_LEVELS = 6          # §60.1 (3): how far group_of climbs the BOM


# --------------------------------------------------------------------------
# row indexes (rebuilt only when the scenario changes structurally)
# --------------------------------------------------------------------------

class OnHandBalance:
    """node -> opening balance, summed from that node's OnHand rows on demand.

    Row positions are structural: they only move when rows are inserted or
    deleted, which is exactly when this index is rebuilt. Quantities are not --
    a scenario can overlay OnHand.Quantity without any structural change, so a
    sum taken once at build time would go on serving a stale balance until some
    unrelated edit happened to rebuild the index. Reading through to the rows
    costs one pass over a node's own rows, and only for the nodes asked about,
    so an incremental recompute does not pay for the whole table.

    ``.get(node, default)`` is the whole interface every caller uses.

    §60.3: when the node's product-group profile names ``onhand_types``, only
    rows whose ``OnHand.Type`` is in that list count; an empty list (the
    default) sums every row, exactly as before.
    """

    __slots__ = ("sc", "rows", "ix")

    def __init__(self, sc, ix=None):
        self.sc = sc
        self.ix = ix           # back-reference for the per-node profile
        self.rows = {}         # node -> [OnHand idx]

    def add(self, node, idx):
        self.rows.setdefault(node, []).append(idx)

    def _idxs(self, node):
        idxs = self.rows.get(node)
        if not idxs:
            return ()
        types = self.ix.profile_of(node)["onhand_types"] if self.ix is not None else ()
        if types:
            idxs = [i for i in idxs
                    if str(self.sc.get("OnHand", i, "Type") or "").strip().lower() in types]
        return idxs

    def get(self, node, default=0.0):
        idxs = self._idxs(node)
        if not idxs:
            return default
        return round(sum(_num(self.sc.get("OnHand", i, "Quantity"))
                         for i in idxs), 6)

    def layers(self, node, pool=None):
        """Section 63.4: the node's on-hand as lot layers ``[(expiry, qty)]``,
        earliest expiry first, ``None`` (never expires) last. Same rows and
        type filter as ``get`` (which stays the summed balance every other
        caller reads); rows with a zero quantity are left out. With ``pool``
        (section 64.3) only the rows of that inventory pool."""
        out = []
        for i in self._idxs(node):
            if pool is not None and self._pool(i) != pool:
                continue
            q = round(_num(self.sc.get("OnHand", i, "Quantity")), 6)
            if q == 0.0:
                continue
            e = self.sc.get("OnHand", i, "ExpiryDate")
            out.append((str(e)[:10] if e not in (None, "") else None, q))
        out.sort(key=lambda t: (t[0] is None, t[0] or ""))
        return out

    def _pool(self, i):
        v = self.sc.get("OnHand", i, "Pool")
        return str(v).strip() if v not in (None, "") else ""

    def by_pool(self, node):
        """Section 64.3: {pool: summed quantity} of the node's rows ("" = the
        rows with a blank Pool, which the prepare pass maps to Part.Pool)."""
        out = {}
        for i in self._idxs(node):
            p = self._pool(i)
            out[p] = round(out.get(p, 0.0) + _num(self.sc.get("OnHand", i, "Quantity")), 6)
        return out

    def __contains__(self, node):
        return node in self.rows

    def __bool__(self):
        return bool(self.rows)


class Index:
    __slots__ = ("sc", "part", "demands", "supplies", "boms", "transfers", "onhand",
                 "source", "sources", "sites", "conv", "forecast", "ctl", "profiles",
                 "calendars", "tp_lead", "yields",
                 "constraints", "cavail", "src_constraints", "constraint_nodes",
                 "alt_pairs", "alt_of", "alt_rev", "sub_groups",
                 "allotments", "attr_rules",
                 "deferrals", "sub_from", "sub_to", "allocations", "mls", "mls_to", "mls_nodes",
                 "where_used", "name_nodes",
                 "jdp_of_snp", "casdp_of_jdp", "snps_of_jdp", "jdps_of_casdp")

    def __init__(self, sc=None):
        self.sc = sc
        self.part = {}
        self.demands = {}      # node -> [IndependentDemand idx]
        self.supplies = {}     # node -> [ScheduledReceipt idx]
        self.boms = {}         # node -> [BillOfMaterial idx] (as assembly)
        self.transfers = {}    # node -> [PartSource idx] of Type Transfer
        self.onhand = OnHandBalance(sc, self)    # node -> summed OnHand.Quantity
        self.source = {}       # node -> primary PartSource idx (lowest Priority)
        self.sources = {}      # node -> [PartSource idx] in row order (§62.3 source_for)
        self.sites = {}        # Site.Value -> Site idx (§62.2 Site.Calendar)
        self.conv = None
        self.forecast = {}
        self.ctl = {k: {} for k in CONTROL_KEYS}
        self.profiles = {}     # §60: group id -> normalised profile (see build_profiles)
        # §62.4 lookups on the light epoch (built in _attach_light / build_lookups)
        self.calendars = {}    # Calendar.Name -> sorted working-day dates
        self.tp_lead = {}      # node -> sorted [(date, lead)] from SNPTimePhasedLeadTimeValue
        self.yields = {}       # node -> {YieldItem: sorted [(date, value)]} from YieldValue
        # §63.1 capacity (light epoch): constraint key = "Name@Site"
        self.constraints = {}        # key -> {"idx", "name", "site", "type"}
        self.cavail = {}             # key -> sorted [(date, rate per day)]
        self.src_constraints = {}    # node -> [(key, factor, fixed)]
        self.constraint_nodes = {}   # key -> sorted [node]
        # §63.2 substitution (light epoch)
        self.alt_pairs = []          # [{"primary", "substitute", "seq", "type", "idx", "in", "out"}]
        self.alt_of = {}             # primary node -> [pair]
        self.alt_rev = {}            # substitute node -> [pair]
        self.sub_groups = {}         # (group value, site | None) -> SubstituteGroup.Type
        # §64.3 allotments (light epoch): node -> [(bucket raw, customer, qty)]
        self.allotments = {}
        # §74 attribute rules (light epoch; None = no usable AttributeMap row)
        self.attr_rules = None
        # §63 / §64 decisions as data (decision epoch): the node passes' inputs
        self.deferrals = {}          # node -> [deferral row dict]
        self.sub_from = {}           # from_node -> [decision row dict]
        self.sub_to = {}             # to_node -> [decision row dict]
        self.allocations = {}        # node -> [AllocationDecision row dict] (§64.2)
        self.mls = {}                # node -> [MlsDecision row dict] (§64.5, by the decision's node)
        self.mls_to = {}             # lender node -> [MlsDecision substitute rows] (§64.5)
        self.mls_nodes = set()       # every node an MlsDecision row is an input of
        # §60.1 structural maps for group resolution (built in build_index)
        self.where_used = {}   # component node -> sorted [assembly node]
        self.name_nodes = {}   # part name -> sorted [node]
        # §60.1 (2): the SNP -> JDP -> CASDP name maps and their reverses. The
        # map is a PLANNING_TABLE on the light epoch, so these are built in
        # _attach_light (see build_name_maps), not here.
        self.jdp_of_snp = {}   # SNP part name -> sorted [JDP part name]
        self.casdp_of_jdp = {} # JDP part name -> sorted [CASDP part name]
        self.snps_of_jdp = {}  # JDP part name -> sorted [SNP part name]
        self.jdps_of_casdp = {}  # CASDP part name -> sorted [JDP part name]

    # ---------- §60.1 product group of a node ----------

    def _own_group(self, node, groups):
        """Part.ProductGroup1 of ``node`` when it names a configured group.
        Read through the scenario every time so a what-if edit of the column
        takes effect immediately (the contract forbids caching this step)."""
        pidx = self.part.get(node)
        if pidx is None or self.sc is None:
            return None
        g = self.sc.get("Part", pidx, "ProductGroup1")
        if g is None:
            return None
        g = str(g).strip()
        return g if g and g in groups else None

    def _group_of_name(self, name, groups):
        for n in self.name_nodes.get(name, ()):
            g = self._own_group(n, groups)
            if g:
                return g
        return None

    def group_of(self, node):
        """§60.1: (1) the node's own Part.ProductGroup1, (2) its JDP then CASDP
        through SNPtoJDPtoCASDP, (3) where-used up to WHERE_USED_LEVELS BOM
        levels, (4) "default". Only group ids present in the ProductGroup
        control table count; anything else is treated as unset."""
        groups = self.ctl.get("ProductGroup") or {}
        # no configured group besides the fallback: nothing can match, so skip
        # the (comparatively costly) climb entirely
        if not groups or (len(groups) == 1 and PRODUCT_GROUP_DEFAULT_ID in groups):
            return PRODUCT_GROUP_DEFAULT_ID
        g = self._own_group(node, groups)
        if g:
            return g
        name = node.partition("@")[0]
        # (2) SNP -> JDP -> CASDP; a JDP node starts at its CASDP
        jdps = self.jdp_of_snp.get(name) or ()
        for jdp in jdps:
            g = self._group_of_name(jdp, groups)
            if g:
                return g
        for jdp in (jdps or (name,)):
            for casdp in self.casdp_of_jdp.get(jdp, ()):
                g = self._group_of_name(casdp, groups)
                if g:
                    return g
        # (3) where-used, breadth first, at most WHERE_USED_LEVELS levels up
        seen = {node}
        frontier = [node]
        for _ in range(WHERE_USED_LEVELS):
            nxt = []
            for n in frontier:
                for parent in self.where_used.get(n, ()):
                    if parent in seen:
                        continue
                    seen.add(parent)
                    g = self._own_group(parent, groups)
                    if g:
                        return g
                    nxt.append(parent)
            if not nxt:
                break
            frontier = nxt
        return PRODUCT_GROUP_DEFAULT_ID

    def profile_of(self, node):
        """The normalised ProductGroup profile that governs ``node`` (§60.3):
        the group's row, else the default row, else the built-in defaults."""
        if not self.profiles:
            return DEFAULT_PROFILE
        return (self.profiles.get(self.group_of(node))
                or self.profiles.get(PRODUCT_GROUP_DEFAULT_ID) or DEFAULT_PROFILE)


# every control table (section 61.3: the knob registry's list)
CONTROL_KEYS = CONTROL_TABLE_NAMES


def _flag(row, col, default):
    v = row.get(col)
    if v is None or str(v).strip() == "":
        return default == "Y"
    return str(v).strip().upper() != "N"


def normalize_profile(row):
    """One ProductGroup row -> the shape the engine reads: Y/N as bools, list
    columns as lower-cased frozensets (empty == no filter == today's behaviour),
    horizon as an int. A missing (None) cell takes the §60.2 default. For
    ``wip_types`` that distinction matters: an absent column means "WIP",
    a present but blank cell means nothing is bucketed as wip."""
    row = row or {}
    out = {
        "orders_count": _flag(row, "orders_count", PRODUCT_GROUP_DEFAULTS["orders_count"]),
        "orders_consume": _flag(row, "orders_consume", PRODUCT_GROUP_DEFAULTS["orders_consume"]),
        "planned_count": _flag(row, "planned_count", PRODUCT_GROUP_DEFAULTS["planned_count"]),
    }
    for col in PRODUCT_GROUP_LIST_COLS:
        v = row.get(col)
        if v is None:
            v = PRODUCT_GROUP_DEFAULTS[col]
        out[col] = frozenset(split_list(v))
    h = row.get("horizon_months")
    try:
        h = int(float(h)) if h not in (None, "") else PRODUCT_GROUP_DEFAULTS["horizon_months"]
    except (TypeError, ValueError):
        h = PRODUCT_GROUP_DEFAULTS["horizon_months"]
    out["horizon_months"] = max(1, min(36, h))
    return out


DEFAULT_PROFILE = normalize_profile({})


def build_profiles(ctl):
    return {gid: normalize_profile(row)
            for gid, row in (ctl.get("ProductGroup") or {}).items()}


def build_index(sc):
    ix = Index(sc)
    for i in sc.rows("Part"):
        nid = sc.get("Part", i, "id")
        if nid is not None:
            ix.part[nid] = i
            name = sc.get("Part", i, "Name")
            if name is not None:
                ix.name_nodes.setdefault(name, []).append(nid)
    for lst in ix.name_nodes.values():
        lst.sort()
    for i in sc.rows("IndependentDemand"):
        k = f'{sc.get("IndependentDemand", i, "PartName")}@{sc.get("IndependentDemand", i, "Site")}'
        ix.demands.setdefault(k, []).append(i)
    for i in sc.rows("ScheduledReceipt"):
        k = f'{sc.get("ScheduledReceipt", i, "PartName")}@{sc.get("ScheduledReceipt", i, "Site")}'
        ix.supplies.setdefault(k, []).append(i)
    for i in sc.rows("BillOfMaterial"):
        k = (f'{sc.get("BillOfMaterial", i, "AssemblyName")}@'
             f'{sc.get("BillOfMaterial", i, "AssemblySiteValue")}')
        ix.boms.setdefault(k, []).append(i)
        comp = (f'{sc.get("BillOfMaterial", i, "ComponentName")}@'
                f'{sc.get("BillOfMaterial", i, "ComponentSiteValue")}')
        wu = ix.where_used.setdefault(comp, [])
        if k not in wu:
            wu.append(k)
    for lst in ix.where_used.values():
        lst.sort()                     # deterministic "first parent with a group"
    if sc.has_table("OnHand"):
        for i in sc.rows("OnHand"):
            k = f'{sc.get("OnHand", i, "PartName")}@{sc.get("OnHand", i, "Site")}'
            ix.onhand.add(k, i)
    best = {}
    for i in sc.rows("PartSource"):
        k = f'{sc.get("PartSource", i, "PartName")}@{sc.get("PartSource", i, "Site")}'
        ix.sources.setdefault(k, []).append(i)
        if sc.get("PartSource", i, "Type") == "Transfer":
            ix.transfers.setdefault(k, []).append(i)
        # lowest Priority wins; ties go to the first row seen
        pr = _num(sc.get("PartSource", i, "Priority"), 1.0)
        if k not in best or pr < best[k]:
            best[k] = pr
            ix.source[k] = i
    if sc.has_table("Site"):
        for i in sc.rows("Site"):
            v = sc.get("Site", i, "Value")
            if v is None or v == "":
                v = sc.get("Site", i, "id")
            if v is not None and v not in ix.sites:
                ix.sites[v] = i
    return ix


def build_control(sc):
    """Control rows keyed by the value they govern.

    Absent rows mean "behave the way the engine did before the control layer
    existed", which is what keeps every pre-existing test valid.
    """
    out = {k: {} for k in CONTROL_KEYS}
    for table in out:
        if not sc.has_table(table):
            continue
        for i in sc.rows(table):
            v = sc.get(table, i, "value")
            if v is not None:
                out[table][v] = sc.row_dict(table, i)
    return out


_MAP_KEYS = ("jdp_of_snp", "casdp_of_jdp", "snps_of_jdp", "jdps_of_casdp")


def build_name_maps(sc):
    """§60.1 (2): SNPtoJDPtoCASDP as four name -> sorted [name] maps (forward
    and reverse). The table is a PLANNING_TABLE, so a what-if edit of it only
    bumps the light epoch: these maps live in the light cache, next to the
    control rows, and never in the structural index."""
    maps = {k: {} for k in _MAP_KEYS}
    if sc.has_table("SNPtoJDPtoCASDP"):
        def add(m, k, v):
            lst = m.setdefault(k, [])
            if v not in lst:
                lst.append(v)

        for i in sc.rows("SNPtoJDPtoCASDP"):
            snp = sc.get("SNPtoJDPtoCASDP", i, "SNP")
            jdp = sc.get("SNPtoJDPtoCASDP", i, "JDP")
            casdp = sc.get("SNPtoJDPtoCASDP", i, "CASDP")
            if snp and jdp:
                add(maps["jdp_of_snp"], snp, jdp)
                add(maps["snps_of_jdp"], jdp, snp)
            if jdp and casdp:
                add(maps["casdp_of_jdp"], jdp, casdp)
                add(maps["jdps_of_casdp"], casdp, jdp)
        for m in maps.values():
            for lst in m.values():
                lst.sort()
    return maps


def _attach_maps(ix, maps):
    for k in _MAP_KEYS:
        setattr(ix, k, maps[k])


def _workday(v):
    if v is None:
        return False
    if isinstance(v, bool):
        return v
    s = str(v).strip().lower()
    return s in ("1", "y", "yes", "true", "1.0")


def build_lookups(sc):
    """§62.4: the wave-1 lookup tables as the passes read them -- working-day
    calendars by name (sorted dates), time-phased lead times and yields per
    node (sorted by EffectiveDate). All three ride the light epoch."""
    calendars, tp_lead, yields = {}, {}, {}
    if sc.has_table("Calendar"):
        for i in sc.rows("Calendar"):
            name = sc.get("Calendar", i, "Name")
            ds = sc.get("Calendar", i, "Date")
            if not name or not ds or not _workday(sc.get("Calendar", i, "Workday")):
                continue
            try:
                calendars.setdefault(str(name).strip(), []).append(_d(ds))
            except ValueError:
                continue
        for lst in calendars.values():
            lst.sort()
    if sc.has_table("SNPTimePhasedLeadTimeValue"):
        for i in sc.rows("SNPTimePhasedLeadTimeValue"):
            k = (f'{sc.get("SNPTimePhasedLeadTimeValue", i, "PartName")}@'
                 f'{sc.get("SNPTimePhasedLeadTimeValue", i, "Site")}')
            ds = sc.get("SNPTimePhasedLeadTimeValue", i, "EffectiveDate")
            lt = sc.get("SNPTimePhasedLeadTimeValue", i, "LeadTime")
            if not ds or lt in (None, ""):
                continue
            try:
                tp_lead.setdefault(k, []).append((_d(ds), int(_num(lt, 0))))
            except ValueError:
                continue
        for lst in tp_lead.values():
            lst.sort()
    if sc.has_table("YieldValue"):
        for i in sc.rows("YieldValue"):
            k = f'{sc.get("YieldValue", i, "PartName")}@{sc.get("YieldValue", i, "Site")}'
            ds = sc.get("YieldValue", i, "EffectiveDate")
            item = sc.get("YieldValue", i, "YieldItem")
            yv = sc.get("YieldValue", i, "YieldValue")
            if not ds or yv in (None, "") or item is None:
                continue
            try:
                yields.setdefault(k, {}).setdefault(str(item), []).append((_d(ds), _num(yv, 1.0)))
            except ValueError:
                continue
        for items in yields.values():
            for lst in items.values():
                lst.sort()
    out = {"calendars": calendars, "tp_lead": tp_lead, "yields": yields}
    out.update(build_capacity_lookups(sc))
    out.update(build_substitution_lookups(sc))
    out["allotments"] = build_allotments(sc)
    return out


def build_allotments(sc):
    """§64.3: Allotment rows per node as (bucket as written, customer, qty);
    the allocation pass normalises the bucket to the GlobalSetting bucket."""
    out = {}
    if not sc.has_table("Allotment"):
        return out
    for i in sc.rows("Allotment"):
        node = f'{sc.get("Allotment", i, "PartName")}@{sc.get("Allotment", i, "Site")}'
        cust = sc.get("Allotment", i, "CustomerId")
        b = sc.get("Allotment", i, "Bucket")
        if cust in (None, "") or b in (None, ""):
            continue
        out.setdefault(node, []).append((str(b)[:10], str(cust), max(0.0, _num(sc.get("Allotment", i, "Quantity")))))
    for lst in out.values():
        lst.sort()
    return out


def build_capacity_lookups(sc):
    """§63.1: the constraint master as the capacity pass reads it. A
    constraint is keyed "Name@Site"; ``cavail`` holds its daily Rate steps;
    ``src_constraints`` the (key, factor, fixed) loads of each node."""
    constraints, cavail, src_constraints, constraint_nodes = {}, {}, {}, {}
    if sc.has_table("Constraint"):
        for i in sc.rows("Constraint"):
            name, site = sc.get("Constraint", i, "Name"), sc.get("Constraint", i, "Site")
            if not name:
                continue
            key = f"{name}@{site}"
            constraints.setdefault(key, {"idx": i, "name": name, "site": site,
                                         "type": sc.get("Constraint", i, "Type")})
    if sc.has_table("ConstraintAvailable"):
        for i in sc.rows("ConstraintAvailable"):
            key = f'{sc.get("ConstraintAvailable", i, "ConstraintName")}@{sc.get("ConstraintAvailable", i, "Site")}'
            ds = sc.get("ConstraintAvailable", i, "Date")
            if not ds:
                continue
            try:
                cavail.setdefault(key, []).append((_d(ds), max(0.0, _num(sc.get("ConstraintAvailable", i, "Rate")))))
            except ValueError:
                continue
        for lst in cavail.values():
            lst.sort()
    if sc.has_table("SourceConstraint"):
        for i in sc.rows("SourceConstraint"):
            node = f'{sc.get("SourceConstraint", i, "PartName")}@{sc.get("SourceConstraint", i, "Site")}'
            key = f'{sc.get("SourceConstraint", i, "ConstraintName")}@{sc.get("SourceConstraint", i, "ConstraintSite")}'
            if key not in constraints:
                continue
            factor = _num(sc.get("SourceConstraint", i, "ConstraintFactor"), 0.0)
            fixed = _num(sc.get("SourceConstraint", i, "FixedConstraintFactor"), 0.0)
            src_constraints.setdefault(node, []).append((key, factor, fixed))
            lst = constraint_nodes.setdefault(key, [])
            if node not in lst:
                lst.append(node)
        for lst in constraint_nodes.values():
            lst.sort()
    return {"constraints": constraints, "cavail": cavail, "src_constraints": src_constraints,
            "constraint_nodes": constraint_nodes}


def build_substitution_lookups(sc):
    """§63.2: AlternatePart pairs (primary -> substitute, by sequence) and the
    SubstituteGroup master ((value, site) -> Type; (value, None) when the row
    names no site)."""
    pairs, alt_of, alt_rev, groups = [], {}, {}, {}
    if sc.has_table("AlternatePart"):
        for i in sc.rows("AlternatePart"):
            p = f'{sc.get("AlternatePart", i, "PrimaryPartName")}@{sc.get("AlternatePart", i, "PrimaryPartSite")}'
            s = f'{sc.get("AlternatePart", i, "SubstitutePartName")}@{sc.get("AlternatePart", i, "SubstitutePartSite")}'
            if p == s or "None@" in p or "None@" in s or p.endswith("@None") or s.endswith("@None"):
                continue
            d_in = sc.get("AlternatePart", i, "EffectiveInDate")
            d_out = sc.get("AlternatePart", i, "EffectiveOutDate")
            pairs.append({"primary": p, "substitute": s, "idx": i,
                          "seq": _num(sc.get("AlternatePart", i, "Sequence"), 0.0),
                          "type": sc.get("AlternatePart", i, "Type"),
                          "in": str(d_in)[:10] if d_in not in (None, "") else None,
                          "out": str(d_out)[:10] if d_out not in (None, "") else None})
        pairs.sort(key=lambda r: (r["primary"], r["seq"], r["substitute"], r["idx"]))
        for r in pairs:
            alt_of.setdefault(r["primary"], []).append(r)
            alt_rev.setdefault(r["substitute"], []).append(r)
    if sc.has_table("SubstituteGroup"):
        for i in sc.rows("SubstituteGroup"):
            v = sc.get("SubstituteGroup", i, "Value")
            if v in (None, ""):
                continue
            site = sc.get("SubstituteGroup", i, "Site")
            key = (str(v), str(site) if site not in (None, "") else None)
            groups.setdefault(key, {"idx": i, "type": sc.get("SubstituteGroup", i, "Type")})
    return {"alt_pairs": pairs, "alt_of": alt_of, "alt_rev": alt_rev, "sub_groups": groups}


def _attach_lookups(ix, lookups):
    ix.calendars = lookups["calendars"]
    ix.tp_lead = lookups["tp_lead"]
    ix.yields = lookups["yields"]
    for k in ("constraints", "cavail", "src_constraints", "constraint_nodes",
              "alt_pairs", "alt_of", "alt_rev", "sub_groups", "allotments"):
        setattr(ix, k, lookups[k])
    ix.attr_rules = lookups.get("attr_rules")


def _sorted_rows(sc, table):
    if not sc.has_table(table):
        return []
    rows = [sc.row_dict(table, i) for i in sc.rows(table)]
    rows.sort(key=lambda r: str(r.get("id")))
    return rows


def build_decisions(sc):
    """§63 / §64: the scenario's own decision rows, indexed by the node that
    reads them -- ConstraintDeferral by ``node`` (the net pass),
    SubstitutionDecision by ``from_node`` and ``to_node`` (the shape pass),
    AllocationDecision by ``node`` (the shape pass), MlsDecision by ``node``
    (prepare / net / shape) and, for the substitute action, by the lender in
    ``param`` (the shape pass). Sorted by id so the passes see them in one
    deterministic order."""
    deferrals, sub_from, sub_to, allocations, mls, mls_to = {}, {}, {}, {}, {}, {}
    for r in _sorted_rows(sc, "ConstraintDeferral"):
        if r.get("node"):
            deferrals.setdefault(r["node"], []).append(r)
    for r in _sorted_rows(sc, "SubstitutionDecision"):
        if r.get("from_node"):
            sub_from.setdefault(r["from_node"], []).append(r)
        if r.get("to_node"):
            sub_to.setdefault(r["to_node"], []).append(r)
    for r in _sorted_rows(sc, "AllocationDecision"):
        if r.get("node"):
            allocations.setdefault(r["node"], []).append(r)
    for r in _sorted_rows(sc, "MlsDecision"):
        if r.get("node"):
            mls.setdefault(r["node"], []).append(r)
        if r.get("action") == "substitute" and r.get("param"):
            mls_to.setdefault(r["param"], []).append(r)
    return {"deferrals": deferrals, "sub_from": sub_from, "sub_to": sub_to,
            "allocations": allocations, "mls": mls, "mls_to": mls_to,
            "mls_nodes": set(mls) | set(mls_to)}


def _attach_decisions(sc, ix):
    de = sc.depoch
    cached = getattr(sc, "_dec_cache", None)
    if cached is None or cached[0] != de:
        cached = (de, build_decisions(sc))
        sc._dec_cache = cached
    for k in ("deferrals", "sub_from", "sub_to", "allocations", "mls", "mls_to", "mls_nodes"):
        setattr(ix, k, cached[1][k])
    return ix


def _attach_light(sc, ix):
    """Forecast and control share one small-table epoch, so editing either one
    does not rebuild the big structural indexes -- and vice versa.

    §60: once a group filters forecast categories, the conversion also depends
    on which group each node resolves to, and that resolution climbs the BOM
    (structural). Only in that case the cache is keyed on the structural epoch
    too; with no such filter configured the v12 behaviour is kept unchanged.
    The SNP/JDP/CASDP name maps ride the same cache (§60.1: light epoch)."""
    from engine.demand import convert

    fe = sc.chain_fepoch()
    ce = sc.chain_epoch()
    cached = getattr(sc, "_fc_cache", None)
    if cached is None or cached[0] != fe or (cached[3] and cached[4] != ce):
        ctl = build_control(sc)
        profiles = build_profiles(ctl)
        maps = build_name_maps(sc)
        # convert() resolves groups via ix, which needs the control rows and
        # the name maps in place before it runs
        ix.ctl, ix.profiles = ctl, profiles
        _attach_maps(ix, maps)
        filtered = any(p["forecast_categories"] or p["ceiling_categories"]
                       for p in profiles.values())
        lookups = build_lookups(sc)
        from engine.passes.attributes import build_rules
        lookups["attr_rules"] = build_rules(sc, ctl)          # §74
        cached = (fe, convert(sc, ix, ctl), ctl, filtered, ce, profiles, maps, lookups)
        sc._fc_cache = cached
    ix.conv = cached[1]
    ix.forecast = cached[1]["forecast"]
    ix.ctl = cached[2]
    ix.profiles = cached[5]
    _attach_maps(ix, cached[6])
    _attach_lookups(ix, cached[7])
    return _attach_decisions(sc, ix)


def get_index(sc):
    ce = sc.chain_epoch()
    cached = getattr(sc, "_mrp_index", None)
    if cached is None or cached[0] != ce:
        cached = (ce, build_index(sc))
        sc._mrp_index = cached
    return _attach_light(sc, cached[1])


# --------------------------------------------------------------------------
# results
# --------------------------------------------------------------------------

@dataclass
class NodeResult:
    node: str
    events: list = field(default_factory=list)
    planned: list = field(default_factory=list)
    explode: dict = field(default_factory=dict)
    casd: list = field(default_factory=list)
    # §62.5: the safety target in force per event day, and the node's binding
    # fence (the PTF date when MPS / AfterPTF makes it bind, else None)
    safety: dict = field(default_factory=dict)
    fence: str = None
    # §63.4: quantity scrapped on expiry; §63.2: the pre-substitution demand
    scrap: float = 0.0
    raw_demand: dict = None
    # §63.2: the safety target in force BEFORE the first event day, as a step
    # series [(from_iso, target)] -- the substitution pass reads it for a
    # shortage dated before the lender's first event (``safety`` only has
    # event days)
    safety_pre: list = field(default_factory=list)
    # §64.2: demand the allocation pass left unmet (the sum of the node's
    # ``unmet`` events)
    unmet: float = 0.0
    # §74: which supply the attribute path gave to which demand
    attr_alloc: list = field(default_factory=list)
    # §79.1: reschedule recommendations of Reschedulable / RecommendOnly receipts
    resched: list = field(default_factory=list)

    def exceptions(self):
        """{exception: count} over the node's planned rows ("" rows excluded).
        A frozen row that also absorbed later shortages (MaxPlannedOrders)
        keeps "frozen" and counts once more under "max_orders"; a row the
        capacity pass pushed to a later bucket (§63.1, ``deferred_from`` set)
        counts under "deferred" on top of whatever its exception column says;
        §64.6 adds "kanban" (a shortage beyond the bin cap)."""
        out = {}
        for p in self.planned:
            e = p.get("exception") or ""
            if e:
                out[e] = out.get(e, 0) + 1
            if p.get("swallowed") and e != "max_orders":
                out["max_orders"] = out.get("max_orders", 0) + 1
            if p.get("deferred_from"):
                out["deferred"] = out.get("deferred", 0) + 1
        return out


@dataclass
class PlanResult:
    today: str = TODAY
    nodes: dict = field(default_factory=dict)
    dep: dict = field(default_factory=dict)        # target -> {source: [events]}
    # §63.1: constraint key -> {bucket iso: {"available", "load"}} (LoadOnly / Constrained)
    capacity: dict = field(default_factory=dict)

    def summary(self):
        planned = late = 0
        max_late = 0
        shortage = []
        for n, nr in self.nodes.items():
            if not nr.planned:
                continue
            shortage.append(n)
            for p in nr.planned:
                # §62.5 / §64.6: a no_orders / kanban row records an uncovered
                # shortage, not an order
                if p.get("exception") not in GAP_EXCEPTIONS:
                    planned += 1
                if p["late_days"] > 0:
                    late += 1
                    if p["late_days"] > max_late:
                        max_late = p["late_days"]
        return {
            "planned": planned,
            "late": late,
            "max_late_days": max_late,
            "shortage_nodes": shortage,
        }

    def snapshot(self):
        """Detached deep copy — safe to compare against after further replans."""
        r = PlanResult(today=self.today)
        for n, nr in self.nodes.items():
            cp = NodeResult(
                node=nr.node,
                events=[dict(e) for e in nr.events],
                planned=[dict(p) for p in nr.planned],
                explode={k: [dict(e) for e in v] for k, v in nr.explode.items()},
                safety=dict(getattr(nr, "safety", {}) or {}),
                fence=getattr(nr, "fence", None),
                scrap=getattr(nr, "scrap", 0.0),
                raw_demand=dict(nr.raw_demand) if getattr(nr, "raw_demand", None) else None,
                safety_pre=list(getattr(nr, "safety_pre", None) or []),
                unmet=getattr(nr, "unmet", 0.0),
                attr_alloc=[dict(a) for a in (getattr(nr, "attr_alloc", None) or [])],
            )
            cp.onhand = getattr(nr, "onhand", 0.0)
            r.nodes[n] = cp
        r.dep = {t: {s: [dict(e) for e in evs] for s, evs in srcs.items()}
                 for t, srcs in self.dep.items()}
        r.capacity = {k: {b: dict(v) for b, v in bk.items()} for k, bk in self.capacity.items()}
        return r

    def late_nodes(self, limit=20):
        """Nodes ranked by how late their worst planned order is (UI helper);
        §63.4 adds the node's scrapped quantity."""
        out = []
        for n, nr in self.nodes.items():
            worst = max((p["late_days"] for p in nr.planned), default=0)
            if worst > 0:
                out.append({"node": n, "late_days": worst,
                            "orders": sum(1 for p in nr.planned if p["late_days"] > 0),
                            "scrap": round(getattr(nr, "scrap", 0.0) or 0.0, 6)})
        out.sort(key=lambda r: -r["late_days"])
        return out[:limit]

    def overloaded(self):
        """§63.1: [(constraint key, bucket, overload)] over the capacity table."""
        out = []
        for key in sorted(self.capacity):
            for b in sorted(self.capacity[key]):
                c = self.capacity[key][b]
                over = round(c["load"] - c["available"], 6)
                if over > EPS:
                    out.append((key, b, over))
        return out

    def pegging(self, depth=0):
        """{top demand ref: {"peg", "late_days", "nodes", "qty"}} -- today's
        single peg per planned order. With ``depth`` > 0 (§64.4,
        GlobalSetting.PeggingDepth) each entry also carries ``segments``: the
        full-level allocation of supply to that demand, [(node, supply_ref,
        qty, level)], from ``where_used``."""
        out = {}
        for n, nr in self.nodes.items():
            for p in nr.planned:
                peg = p.get("peg")
                if not peg:
                    continue
                cur = out.setdefault(peg, {"peg": peg, "late_days": 0, "nodes": [], "qty": 0.0})
                cur["late_days"] = max(cur["late_days"], p["late_days"])
                cur["qty"] = round(cur["qty"] + p["qty"], 6)
                if n not in cur["nodes"]:
                    cur["nodes"].append(n)
        if depth and depth > 0:
            for top, node, sref, qty, level in self.where_used(depth):
                cur = out.setdefault(top, {"peg": top, "late_days": 0, "nodes": [], "qty": 0.0})
                cur.setdefault("segments", []).append((node, sref, qty, level))
        return out

    def peg_segments(self):
        """§64.4, level 0 of full-level pegging: per node, the supply events
        (on hand first, then receipts and planned receipts in date order)
        are consumed by the demand events in date order, first in first out;
        -> {node: [(supply_ref, demand_ref, qty)]}. Every unit of supply is
        pegged at most once and the pegged total equals what demand consumed;
        demand no supply reaches (a negative balance) is not pegged."""
        out = {}
        for n, nr in self.nodes.items():
            supplies = []
            oh = round(getattr(nr, "onhand", 0.0) or 0.0, 6)
            if oh > EPS:
                supplies.append([f"OH:{n}", oh])
            demands = []
            for e in sorted(nr.events, key=lambda e: (e["date"], _KIND_ORDER.get(e["kind"], 1), e.get("ref") or "")):
                k = e["kind"]
                if k in ("receipt", "planned"):
                    if e["qty"] > EPS:
                        supplies.append([e.get("ref") or f"{k}:{n}:{e['date']}", round(e["qty"], 6)])
                elif k == "demand" and e["qty"] > EPS:
                    demands.append([e.get("ref") or "", round(e["qty"], 6), e["date"]])
            segs = []
            si = 0
            for dref, dq, _dd in demands:
                left = dq
                while left > EPS and si < len(supplies):
                    sref, sq = supplies[si]
                    if sq <= EPS:
                        si += 1
                        continue
                    take = min(left, sq)
                    segs.append((sref, dref, round(take, 6)))
                    supplies[si][1] = round(sq - take, 6)
                    left = round(left - take, 6)
                    if supplies[si][1] <= EPS:
                        si += 1
            if segs:
                out[n] = segs
        return out

    def where_used(self, depth):
        """§64.4: [(top_demand, node, supply_ref, qty, level)] -- each node's
        level-0 pegging segments chained up through the explosion: a demand
        ref ``PO:<parent>:<k>`` is the parent's planned order, whose own
        segments say which parent demands it serves, and so on for up to
        ``depth`` levels (a ``SUB:`` ref continues through the borrower's
        ref). The chaining stays first in first out: a segment occupies a
        slice of what its demand consumed, and that slice maps onto the same
        relative slice of the parent order's own allocation sequence, so a
        supply follows the identity of the parent demand that actually took
        it instead of being smeared pro rata over every top. ``depth`` 0 (the
        GlobalSetting.PeggingDepth default) means full-level pegging is off
        and nothing is returned."""
        if not depth or depth <= 0:
            return []
        segs = self.peg_segments()
        # (node, supply_ref) -> [(demand_ref, qty, offset in that demand's
        # own consumption sequence)], FIFO; (node, demand_ref) -> its total.
        by_supply, dem_total = {}, {}
        for n, lst in segs.items():
            off = {}
            for sref, dref, q in lst:
                o = off.get(dref, 0.0)
                by_supply.setdefault((n, sref), []).append((dref, q, o))
                off[dref] = o + q
            for dref, tot in off.items():
                dem_total[(n, dref)] = tot
        memo = {}

        def tops(node, dref, lo, hi, level):
            """{top ref: [fraction, level reached]} of the slice ``[lo, hi)``
            of what demand ``dref`` consumed at ``node``."""
            ref = dref[4:] if dref.startswith("SUB:") else dref
            if level >= depth or not ref.startswith("PO:") or hi - lo <= EPS:
                return {ref: [1.0, level]}
            key = (node, dref, round(lo, 6), round(hi, 6), level)
            hit = memo.get(key)
            if hit is not None:
                return hit
            parent = ref[3:].rsplit(":", 1)[0]
            dist = by_supply.get((parent, ref))
            total = sum(q for _d, q, _o in dist) if dist else 0.0
            mine = dem_total.get((node, dref), 0.0)
            if not dist or parent not in self.nodes or total <= EPS or mine <= EPS:
                return {ref: [1.0, level]}
            # the same relative slice of the parent order's allocations
            a, b = lo * total / mine, hi * total / mine
            out, cur = {}, 0.0
            for pref, q, poff in dist:
                start, cur = cur, cur + q
                lo2, hi2 = max(a, start), min(b, cur)
                if hi2 - lo2 <= EPS:
                    continue
                w = (hi2 - lo2) / (b - a)
                for top, (frac, lvl) in tops(parent, pref, poff + lo2 - start,
                                             poff + hi2 - start, level + 1).items():
                    acc = out.setdefault(top, [0.0, lvl])
                    acc[0] += frac * w
                    acc[1] = max(acc[1], lvl)
            if not out:
                return {ref: [1.0, level]}
            memo[key] = out
            return out

        rows = []
        for n in sorted(segs):
            acc, off = {}, {}
            for sref, dref, q in segs[n]:
                o = off.get(dref, 0.0)
                off[dref] = o + q
                for top, (frac, lvl) in tops(n, dref, o, o + q, 0).items():
                    k = (top, sref, lvl)
                    acc[k] = acc.get(k, 0.0) + q * frac
            for (top, sref, lvl), q in sorted(acc.items()):
                if q > EPS:
                    rows.append((top, n, sref, round(q, 6), lvl))
        return rows

    def node_table(self, node, bucket="week"):
        nr = self.nodes.get(node)
        if not nr:
            return []

        def bstart(iso):
            d = _d(iso)
            if bucket == "week":
                d = d - timedelta(days=d.weekday())
            elif bucket == "month":
                d = d.replace(day=1)
            return d.isoformat()

        buckets = {}
        for e in sorted(nr.events, key=lambda e: e["date"]):
            b = buckets.setdefault(bstart(e["date"]), {
                "bucket": bstart(e["date"]), "demand": 0.0,
                "sched_receipt": 0.0, "planned_receipt": 0.0, "projected": 0.0,
                "safety": 0.0, "scrap": 0.0, "unmet": 0.0})
            if e["kind"] == "demand":
                b["demand"] += e["qty"]
            elif e["kind"] == "receipt":
                b["sched_receipt"] += e["qty"]
            elif e["kind"] == "scrap":
                b["scrap"] += e["qty"]             # §63.4: expired lots written off
            elif e["kind"] == "unmet":
                b["unmet"] += e["qty"]             # §64.2: demand left unmet by allocation
            else:
                b["planned_receipt"] += e["qty"]
        # §62.5: the safety target in force at the end of each bucket (the
        # netting records one per event day; the last day of the bucket wins)
        for day, tgt in sorted((getattr(nr, "safety", None) or {}).items()):
            b = buckets.get(bstart(day))
            if b is not None:
                b["safety"] = round(tgt, 6)
        rows = [buckets[k] for k in sorted(buckets)]
        bal = nr.onhand if hasattr(nr, "onhand") else 0.0
        for r in rows:
            bal += r["sched_receipt"] + r["planned_receipt"] - r["demand"] - r["scrap"]
            r["projected"] = round(bal, 6)
            for k in ("demand", "sched_receipt", "planned_receipt", "scrap", "unmet"):
                r[k] = round(r[k], 6)
        return rows



# --------------------------------------------------------------------------
# per-node netting: the pass chain (section 61.1)
# --------------------------------------------------------------------------

NODE_PASSES = (_prepare_pass.run, _shape_pass.run, _net_pass.run, _explode_pass.run)


def compute_node(sc, node, dep_demand, today=TODAY, ix=None):
    """One node's plan: prepare -> shape -> net -> explode over a NodeContext.

    Every pass is a pure function of the context (the node's own rows, the
    dependent demand handed down, the policy it resolves) and never reads
    another node's result -- see engine/passes/__init__.py. That is what lets
    engine/incremental.py call this for a dirty subset and get the same answer
    as a cold full plan.
    """
    ix = ix or get_index(sc)
    res = NodeResult(node=node)
    pidx = ix.part.get(node)
    if pidx is None:
        return res
    ctx = NodeContext(sc=sc, node=node, ix=ix, today=today, dep_demand=dep_demand, pidx=pidx)
    for run in NODE_PASSES:
        run(ctx)
    res.events = ctx.out
    res.planned = ctx.planned
    res.onhand = ctx.onhand
    res.casd = ctx.casd
    res.explode = ctx.explode
    res.safety = ctx.safety_series
    res.safety_pre = ctx.safety_pre
    # §62.5 / review: the node endpoint reports the BINDING fence (MPS or
    # AfterPTF), not a PTF date no rule enforces
    res.fence = ctx.fence.isoformat() if ctx.fence is not None else None
    res.scrap = ctx.scrap
    res.raw_demand = ctx.raw_demand
    res.unmet = ctx.unmet
    res.attr_alloc = ctx.attr_alloc
    res.resched = ctx.resched
    return res


# --------------------------------------------------------------------------
# replanning a set of nodes (shared by plan() and the incremental planner)
# --------------------------------------------------------------------------

def replan(sc, graph, ix, res, dirty, today, out_map, forced=()):
    """Recompute ``dirty`` (and whatever their changed explosions reach) in
    topological order, updating ``res`` and the dependent-demand cache.

    ``out_map`` is node -> set(targets it feeds); children are marked dirty
    only when a parent's contribution to them actually changed. ``forced``
    nodes are recomputed even when nothing reached them (section 63: a node
    whose decision rows were cleared must be replanned decision-free).
    Returns (recomputed nodes in order, number of candidates walked)."""
    dirty = set(dirty) | set(forced)
    cand = set(dirty) | graph.descendants(dirty)
    done = []
    for node in graph.topo_subset(cand):
        if node not in dirty:
            continue
        dirty.discard(node)
        incoming = []
        for evs in res.dep.get(node, {}).values():
            incoming.extend(evs)
        nr = compute_node(sc, node, incoming, today, ix)
        res.nodes[node] = nr
        done.append(node)
        new = nr.explode
        old = out_map.get(node, set())
        for tgt in old - set(new):
            srcs = res.dep.get(tgt)
            if srcs and node in srcs:
                del srcs[node]
                dirty.add(tgt)
        for tgt, evs in new.items():
            srcs = res.dep.setdefault(tgt, {})
            if srcs.get(node) != evs:
                srcs[node] = evs
                dirty.add(tgt)
        out_map[node] = set(new)
    return done, len(cand)


# --------------------------------------------------------------------------
# full plan
# --------------------------------------------------------------------------

def plan(sc, graph=None, today=TODAY):
    """The cold plan: every node decision-free in topological order, then the
    global passes settle their decisions (section 63: node pass -> global
    pass -> replan the affected cone, up to GlobalSetting.ConstraintIterations
    rounds). The decision tables of ``sc`` are rewritten with the result."""
    g = graph or Graph.build(sc)
    global_.clear_decisions(sc)
    ix = get_index(sc)
    res = PlanResult(today=today)
    dep = {}
    for node in g.topo:
        incoming = []
        for evs in dep.get(node, {}).values():
            incoming.extend(evs)
        nr = compute_node(sc, node, incoming, today, ix)
        res.nodes[node] = nr
        for child, evs in nr.explode.items():
            dep.setdefault(child, {})[node] = evs
    res.dep = dep
    if global_.active():
        out_map = {}
        for tgt, srcs in dep.items():
            for src in srcs:
                out_map.setdefault(src, set()).add(tgt)
        from engine.incremental import planner_shell      # lazy: incremental imports this module

        ctx = global_.PlanContext(sc=sc, ix=ix, graph=g, res=res, today=today,
                                  planner=planner_shell(sc, g, res, out_map, today))
        global_.settle(ctx, set(g.topo),
                       lambda nodes: replan(sc, g, ctx.ix, res, set(), today, out_map,
                                            forced=nodes)[0])
    return res
