"""Capable-to-promise availability: the bottom-up pass after netting (sections 78, 79).

Maestro runs its CTP algorithm after netting (Data Model and Analytics Guide,
chapter 18 "Capable-to-Promise calculations" and chapter 29 "Constraint
Analysis calculations"): it walks the product structure upward, determines each
supply's material start date from the availability of its components, then its
available date from the material start, the constraints of its source and its
lead time, and allots the supplies of every part to the part's demands. A
demand's available date is the latest supply it received; a dependent demand
hands that date up to the supply that exploded it. The result is an
AvailableDate and an on-time quantity per demand, the gating part (and
gating constraint), the late supplies on its chain and -- because every
allotment is kept -- full-level pegging that can be read for one demand or one
supply without walking the whole network.

This module does that on a finished DbSim plan; it never changes the plan.
Per node, every supplier before its consumers:

  * supply: on hand (available today), scheduled / co-product receipts (their
    date; a receipt the netting rescheduled -- section 79.1 -- is available on
    its resched date: the recommended date when Reschedulable, its own due date
    when RecommendOnly), planned orders.
  * a planned order's material start: the date every component has delivered
    the units it needs (the minimum over the components' cumulative
    availability). Part.IncrementalRule = On splits the order into segments,
    one per material date (guide 18, "Incremental availability"); Off (the
    default) keeps it whole, available when its last unit's material is.
  * constraints (guide 29): a source loading a constraint whose type is
    Constrained consumes the constraint's bucket capacity from
    max(material start, calculated start) onward -- orders of higher planning
    priority first -- and is available a lead time after the bucket it gets;
    the netting's own deferral is replaced by this schedule. Other orders are
    available max(own date, material start + lead time); the own date carries
    the fence and the release clamp at today.
  * allotment (guide 18, "Allocation of supply to demand"): supplies sorted by
    available date descending; demands in two lists, by due date and by
    priority, both descending (latest due / lowest priority on top). The
    latest supply goes to the latest-due demand when it is on time for it;
    otherwise to the excess ("None") demand while excess supply remains, else
    to the lowest-priority, latest demand. Excess demand is trimmed from the
    top of the priority list (those units stay unavailable).
    PartType.ATPCTPRule = Latest trims the latest supplies as excess before the
    loop; Earliest (the default) lets late supply fall to the excess first.
    Then, in the guide's order: fair / equal share (guide 18, "Allocating
    limited supplies") among demands of one priority whose
    OrderPriority.AllocationType is FairShare / EqualShare, inside one
    GlobalSetting.AllocationBucket interval, on parts whose
    PartType.SupplyShareRule is Use; and PartType.OnTimeAllocationRule =
    ImproveWithTolerance (guide 18, "Improve on-time quantity by reallocating
    late supply"): supply later than its demand's tolerance date
    (GlobalSetting.ForecastCalendar interval of the due date plus
    Part.UnsatisfiedDemandTolerance intervals) is freed and handed first, to
    each unsatisfied demand in turn, as the latest free supply still inside
    its tolerance, then the earliest free supply.

OrderPriority.PlanningPriority ranks demands (lower = more important; 100 for
anything that is not an IndependentDemand row); a dependent demand carries the
priority of the top demand its parent order is pegged to.

Gating: every supply segment remembers which node's own date decided it -- the
node itself when its own date binds (fence, clamp at today, receipt date,
constraint), otherwise the binding component's gate. A late top demand's
gating part is the gate of its latest segment; a constraint there is the
gating constraint.

Pegging is read from the allotments, owner first (the guide calls the
full-level pegging tables "calculation intensive"; filters go through the
owner reference so only those records are computed): ``consumed_for_demand``
walks down from given demands, ``where_consumed`` walks up from a node's
supplies. Inside a planned order the units keep their availability order, so
the k-th unit of an order maps onto the k-th units of each component's
allotments -- identity, not pro rata.
"""
import calendar
from datetime import date, timedelta

from engine.passes.context import EPS, GAP_EXCEPTIONS, Row, num

NONE_REF = "None"                       # Maestro's excess supply / unsatisfied demand
MAX_LEVELS = 60                          # guard against a cyclic chain
MAX_BUCKETS = 120                        # capacity buckets scanned ahead (~2 years of weeks)


def _d(iso):
    return date.fromisoformat(str(iso)[:10])


def _key(avail):
    """Sort key of an available date (None = never = latest)."""
    return "9999-12-31" if avail is None else avail


def _base(ref):
    """A substitution moves a dependent demand to the lender as 'SUB:<ref>'."""
    ref = str(ref)
    return ref[4:] if ref.startswith("SUB:") else ref


def _parent_of(ref):
    """'PO:<part>@<site>:<k>' -> '<part>@<site>' (None for a top demand)."""
    b = _base(ref)
    if not b.startswith("PO:"):
        return None
    return b[3:].rsplit(":", 1)[0]


def _plus(iso, days):
    return (_d(iso) + timedelta(days=int(days))).isoformat()


class Segment:
    __slots__ = ("avail", "qty", "u0", "gate")

    def __init__(self, avail, qty, u0, gate):
        self.avail, self.qty, self.u0, self.gate = avail, qty, u0, gate


class Supply:
    """One supply at a node: on hand, a receipt or a planned order."""
    __slots__ = ("node", "ref", "kind", "qty", "own", "segs", "comps", "lead", "row", "prio",
                 "calc_start", "base_due")

    def __init__(self, node, ref, kind, qty, own, lead=0, row=None):
        self.node, self.ref, self.kind, self.qty, self.own = node, ref, kind, qty, own
        self.lead, self.row = lead, row
        self.segs = []
        self.comps = {}          # (child node, demand ref there) -> child units per unit
        self.prio = 100
        self.calc_start = None
        self.base_due = own


class Alloc:
    """One allotment at ``node``: ``qty`` units of supply ``sref`` segment
    ``seg`` (starting ``soff`` into it) given to demand ``dref``."""
    __slots__ = ("node", "sref", "seg", "soff", "dref", "qty", "avail", "need", "dpos", "gate")

    def __init__(self, node, sref, seg, soff, dref, qty, avail, need, gate):
        self.node, self.sref, self.seg, self.soff = node, sref, seg, soff
        self.dref, self.qty, self.avail, self.need, self.gate = dref, qty, avail, need, gate
        self.dpos = 0.0          # position inside the demand's availability order


class Availability:
    """The bottom-up CTP result of one plan."""

    def __init__(self, today):
        self.today = today
        self.supplies = {}       # (node, ref) -> Supply
        self.by_demand = {}      # (node, demand ref) -> [Alloc] in availability order
        self.by_supply = {}      # (node, supply ref) -> [Alloc]
        self.demands = {}        # (node, demand ref) -> {"due", "qty", "prio", "peg", "top"}
        self.unsat = {}          # (node, demand ref) -> qty no supply reaches
        self.tops = {}           # top demand ref -> summary dict
        self.capacity = {}       # constraint key -> {bucket: used load} (section 79.2)
        self.capacity_rules = {} # constraint key -> "week" | "month"
        self.ms = 0.0

    def summary_rows(self, refs=None):
        """The top-demand summaries (all, or the ids in ``refs``) as new dicts."""
        src = self.tops.values() if refs is None else (self.tops[r] for r in refs if r in self.tops)
        return [dict(r) for r in src]

    def demand_segments(self, node, dref):
        """[(available date|None, qty)] of what demand ``dref`` received."""
        out = [(a.avail, a.qty) for a in self.by_demand.get((node, dref), ())]
        short = self.unsat.get((node, dref), 0.0)
        if short > EPS:
            out.append((None, short))
        return out


# ---------------------------------------------------------------- policy

class _Policy:
    """The switches the pass reads, memoised per node / demand."""

    def __init__(self, sc, ix, today):
        from engine.policy import PolicyContext, resolve

        self.sc, self.ix, self.today = sc, ix, today
        self.pctx = PolicyContext(sc, ix)
        self._r = resolve
        self.memo = {}
        self._prio = {}
        self.calendar = resolve("GlobalSetting.ForecastCalendar", ctx=self.pctx) or "Week"
        self.alloc_bucket = "month" if resolve("GlobalSetting.AllocationBucket", ctx=self.pctx) == "month" \
            else "week"

    def _part(self, node, knob, default):
        k = (node, knob)
        if k in self.memo:
            return self.memo[k]
        v = default
        pidx = self.ix.part.get(node)
        if pidx is not None:
            v = self._r(knob, part_row=Row(self.sc, "Part", pidx), ctx=self.pctx)
        self.memo[k] = v
        return v

    def atp_rule(self, node):
        return self._part(node, "PartType.ATPCTPRule", "Earliest")

    def incremental(self, node):
        return self._part(node, "Part.IncrementalRule", "Off") == "On"

    def commit_high(self, node):
        return self._part(node, "PartType.CommitLevel", "Low") == "High"

    def improve(self, node):
        return self._part(node, "PartType.OnTimeAllocationRule", "Normal") == "ImproveWithTolerance"

    def share(self, node):
        return self._part(node, "PartType.SupplyShareRule", "Ignore") == "Use"

    def tolerance(self, node):
        return max(0, int(num(self._part(node, "Part.UnsatisfiedDemandTolerance", 0), 0)))

    def _order(self, ref, knob, default):
        k = (ref, knob)
        if k in self.memo:
            return self.memo[k]
        v = default
        if ref and self.sc.has_table("IndependentDemand"):
            idx = self.sc.idx_of("IndependentDemand", ref)
            if idx is not None:
                v = self._r(knob, order_row=Row(self.sc, "IndependentDemand", idx), ctx=self.pctx)
        self.memo[k] = v
        return v

    def prio(self, ref):
        v = self._prio.get(ref)
        if v is None:
            v = self._prio[ref] = int(num(self._order(ref, "OrderPriority.PlanningPriority", 100), 100))
        return v

    def alloc_type(self, ref):
        return self._order(ref, "OrderPriority.AllocationType", "FirstComeFirstServed")

    def tol_date(self, node, due):
        """Guide 18: the end of the ForecastCalendar interval holding ``due``,
        UnsatisfiedDemandTolerance intervals later."""
        n = self.tolerance(node)
        d = _d(due)
        if self.calendar == "Everyday":
            return (d + timedelta(days=n)).isoformat()
        if self.calendar == "Month":
            y, m = d.year, d.month + n
            y, m = y + (m - 1) // 12, (m - 1) % 12 + 1
            return date(y, m, calendar.monthrange(y, m)[1]).isoformat()
        end = d + timedelta(days=6 - d.weekday())               # Sunday of the due week
        return (end + timedelta(days=7 * n)).isoformat()

    def bucket(self, due):
        d = _d(due)
        return d.replace(day=1).isoformat() if self.alloc_bucket == "month" \
            else (d - timedelta(days=d.weekday())).isoformat()


class _Capacity:
    """Section 79.2 (guide 29): the Constrained constraints' bucket capacity,
    consumed by the supplies in the order the pass schedules them."""

    def __init__(self, sc, ix, pctx):
        from engine.policy import resolve

        self.ix = ix
        self.rules = {}
        for key, c in (getattr(ix, "constraints", None) or {}).items():
            row = Row(sc, "Constraint", c["idx"])
            if resolve("ConstraintType.ProcessingRule", constraint_row=row, ctx=pctx) != "Constrained":
                continue
            bk = resolve("ConstraintType.Bucket", constraint_row=row, ctx=pctx)
            self.rules[key] = "month" if bk == "month" else "week"
        self.used = {}
        self._avail = {}

    def keys(self, node):
        if not self.rules:
            return []
        return [(k, f, fx) for k, f, fx in (self.ix.src_constraints.get(node, ()) or ()) if k in self.rules]

    def avail(self, key, b):
        from engine.passes.global_capacity import available

        m = (key, b)
        v = self._avail.get(m)
        if v is None:
            v = self._avail[m] = available(self.ix.cavail.get(key), b, self.rules[key])
        return v

    def schedule(self, key, factor, fixed, earliest, qty):
        """[(start iso | None, qty)]: the pieces of ``qty`` units as the
        constraint's buckets take them, from ``earliest`` on (None = no room
        within MAX_BUCKETS)."""
        from engine.passes.global_capacity import bucket_start, next_bucket

        kind = self.rules[key]
        used = self.used.setdefault(key, {})
        factor, fixed = max(0.0, float(factor or 0.0)), max(0.0, float(fixed or 0.0))
        if factor <= EPS and fixed <= EPS:
            return [(earliest, qty)]
        e = _d(earliest)
        b = bucket_start(e, kind)
        left, first, out = qty, True, []
        for _ in range(MAX_BUCKETS):
            free = round(self.avail(key, b) - used.get(b, 0.0), 6)
            need_fixed = fixed if first else 0.0
            if free > need_fixed + EPS or (factor <= EPS and free >= need_fixed - EPS):
                units = left if factor <= EPS else min(left, (free - need_fixed) / factor)
                if units > EPS or (factor <= EPS and first):
                    used[b] = round(used.get(b, 0.0) + units * factor + need_fixed, 6)
                    out.append((max(e, b).isoformat(), round(units, 6)))
                    left = round(left - units, 6)
                    first = False
            if left <= EPS:
                return out
            b = next_bucket(b, kind)
        out.append((None, round(left, 6)))
        return out


# ---------------------------------------------------------------- order

def _bottom_up(nodes, kids):
    """Every node after all the nodes it draws on (iterative post-order; a
    cycle is cut where it closes)."""
    seen, out = set(), []
    for root in sorted(nodes):
        if root in seen:
            continue
        seen.add(root)
        stack = [(root, iter(sorted(kids.get(root, ()))))]
        while stack:
            node, it = stack[-1]
            nxt = next(it, None)
            if nxt is None:
                stack.pop()
                out.append(node)
                continue
            if nxt in seen or nxt not in nodes:
                continue
            seen.add(nxt)
            stack.append((nxt, iter(sorted(kids.get(nxt, ())))))
    return out


# ---------------------------------------------------------------- supplies

def _own_date(p):
    """A planned order's own available date: its receipt, pushed by whatever
    lateness the netting recorded (fence, clamp at today, deferral)."""
    rec = str(p["receipt_date"])[:10]
    need = str(p.get("need_date") or rec)[:10]
    late = int(p.get("late_days") or 0)
    return max(rec, (_d(need) + timedelta(days=late)).isoformat())


def _own_reason(p, today):
    if p.get("deferred_from"):
        return "capacity"
    if p.get("exception") == "frozen":
        return "fence"
    if str(p.get("release_date"))[:10] <= today and int(p.get("late_days") or 0) > 0:
        return "lead_time"
    return "plan"


def _lead(p):
    if p.get("lead_days") is not None:
        return int(p["lead_days"])
    return max(0, (_d(p["receipt_date"]) - _d(p["release_date"])).days)


def _material(av, sup):
    """[(material start iso | None, qty, binding component gate | None)]:
    when each slice of planned order ``sup`` has every component (guide 18:
    the date some supply of all components is available, and how much of the
    assembly it builds)."""
    curves = []
    for (child, dref), ratio in sup.comps.items():
        if ratio <= EPS:
            continue
        cum, pts = 0.0, []
        for a in av.by_demand.get((child, dref), ()):
            cum = round(cum + a.qty / ratio, 9)
            pts.append((a.avail, cum, a))
        curves.append((child, pts))
    if not curves:
        return [(sup.calc_start, sup.qty, None)]
    dates = sorted({p[0] for _c, pts in curves for p in pts if p[0] is not None})
    out, done = [], 0.0
    for d in dates:
        level, bind = None, None
        for child, pts in curves:
            got, last = 0.0, None
            for avail, cum, a in pts:
                if avail is not None and avail <= d:
                    got, last = cum, a
            # the binding component: least delivered; on a tie the one that
            # delivered on this very date (it arrived last)
            if level is None or got < level - 1e-9 or (abs(got - level) <= 1e-9 and last is not None
                                                        and last.avail == d):
                level, bind = got, last
        level = min(level or 0.0, sup.qty)
        inc = round(level - done, 6)
        if inc <= EPS:
            continue
        out.append((d, inc, (bind.gate if bind is not None and bind.gate else None)))
        done = level
    if sup.qty - done > EPS:
        miss = (sup.node, "no_supply")
        for child, pts in curves:
            if not pts or pts[-1][1] < sup.qty - 1e-9:
                miss = (child, "no_supply")
                break
        out.append((None, round(sup.qty - done, 6), miss))
    return out


def _collapse(mat):
    """Part.IncrementalRule = Off: the order is one piece, its material start
    the latest (None when any slice has none)."""
    if len(mat) <= 1:
        return mat
    qty = round(sum(q for _m, q, _g in mat), 6)
    if any(m is None for m, _q, _g in mat):
        g = next(g for m, _q, g in mat if m is None)
        return [(None, qty, g)]
    m, _q, g = max(mat, key=lambda t: t[0])
    return [(m, qty, g)]


def _finish(sup, raw, today):
    """Merge [(avail, qty, gate)] into the supply's segments (unit order)."""
    merged = []
    for avail, q, gate in sorted(raw, key=lambda t: _key(t[0])):
        if q <= EPS:
            continue
        if merged and merged[-1][0] == avail and merged[-1][2] == gate:
            merged[-1][1] = round(merged[-1][1] + q, 6)
        else:
            merged.append([avail, round(q, 6), gate])
    u0, out = 0.0, []
    for avail, q, gate in merged:
        out.append(Segment(avail, q, u0, gate))
        u0 = round(u0 + q, 6)
    sup.segs = out


def _unconstrained(sup, mat, today):
    """Available max(own date, material start + lead) per material slice."""
    own_gate = (sup.node, _own_reason(sup.row, today))
    raw = []
    for m, q, g in mat:
        if m is None:
            raw.append((None, q, g or (sup.node, "no_supply")))
            continue
        start = _plus(m, sup.lead)
        if sup.own >= start:
            raw.append((sup.own, q, own_gate))
        else:
            raw.append((start, q, g or (sup.node, "plan")))
    _finish(sup, raw, today)


def _constrained(sup, mat, keys, cap, today):
    """Section 79.2: the slices take bucket capacity of every Constrained
    constraint of the source from max(material start, calculated start) on;
    a unit is available a lead time after the latest bucket any constraint
    gives it, never before the order's due date (nor its fence)."""
    raw = []
    fixed_done = set()
    for m, q, g in mat:
        if m is None:
            raw.append((None, q, g or (sup.node, "no_supply")))
            continue
        earliest = max(m, sup.calc_start)
        # per constraint: cumulative units by start date
        per_key = []
        for key, f, fx in keys:
            pieces = cap.schedule(key, f, 0.0 if key in fixed_done else fx, earliest, q)
            fixed_done.add(key)
            per_key.append((key, pieces))
        # unit-aligned: the k-th unit starts when every constraint has started it
        pos, cuts = 0.0, []
        for key, pieces in per_key:
            c = 0.0
            for start, pq in pieces:
                c = round(c + pq, 6)
                cuts.append(c)
        cuts = sorted({min(c, q) for c in cuts if c > EPS})
        for c in cuts:
            if c - pos <= EPS:
                continue
            start, bind = earliest, None
            for key, pieces in per_key:
                c2 = 0.0
                for st, pq in pieces:
                    c2 = round(c2 + pq, 6)
                    if c2 >= c - 1e-9:
                        if st is None:
                            start, bind = None, key
                        elif start is not None and st > start:
                            start, bind = st, key
                        break
            qty = round(c - pos, 6)
            pos = c
            if start is None:
                raw.append((None, qty, (sup.node, "capacity", bind)))
                continue
            avail = max(sup.base_due, _plus(start, sup.lead))
            mat_avail = max(sup.base_due, _plus(earliest, sup.lead))
            if avail > mat_avail and bind is not None:
                gate = (sup.node, "capacity", bind)
            elif sup.base_due >= _plus(earliest, sup.lead):
                gate = (sup.node, _own_reason(dict(sup.row, deferred_from=None), today))
            else:
                gate = g or (sup.node, "plan")
            raw.append((avail, qty, gate))
    _finish(sup, raw, today)


# ---------------------------------------------------------------- allotment

def _allot(av, node, supplies, demands, pol):
    """Maestro's allotment at one node, then fair share and on-time
    reallocation. ``supplies`` [(Supply, seg index)], ``demands`` [dict]."""
    rule = pol.atp_rule(node)
    tot_s = sum(s.segs[i].qty for s, i in supplies)
    tot_d = sum(d["qty"] for d in demands)
    rem = {d["ref"]: d["qty"] for d in demands}
    by_ref = {d["ref"]: d for d in demands}
    bydue = sorted(demands, key=lambda d: (d["due"], d["prio"], d["ref"]), reverse=True)
    byprio = sorted(demands, key=lambda d: (d["prio"], d["due"], d["ref"]), reverse=True)
    if tot_d > tot_s + EPS:
        cut = round(tot_d - tot_s, 6)
        for d in byprio:
            if cut <= EPS:
                break
            take = min(rem[d["ref"]], cut)
            if take <= EPS:
                continue
            rem[d["ref"]] = round(rem[d["ref"]] - take, 6)
            k = (node, d["ref"])
            av.unsat[k] = round(av.unsat.get(k, 0.0) + take, 6)
            cut = round(cut - take, 6)
    excess = max(0.0, round(tot_s - tot_d, 6))
    order = sorted(supplies, key=lambda si: (_key(si[0].segs[si[1]].avail), si[0].ref, si[1]), reverse=True)
    left = {(s.ref, i): s.segs[i].qty for s, i in order}
    used = {(s.ref, i): 0.0 for s, i in order}
    if rule == "Latest" and excess > EPS:
        for s, i in order:
            if excess <= EPS:
                break
            take = min(left[(s.ref, i)], excess)
            left[(s.ref, i)] = round(left[(s.ref, i)] - take, 6)
            used[(s.ref, i)] = round(used[(s.ref, i)] + take, 6)
            excess = round(excess - take, 6)
    ptr_due, ptr_prio = [0], [0]
    allocs = []

    def top(lst, ptr):
        while ptr[0] < len(lst) and rem[lst[ptr[0]]["ref"]] <= EPS:
            ptr[0] += 1
        return lst[ptr[0]] if ptr[0] < len(lst) else None

    def give(s, i, d, take):
        seg = s.segs[i]
        allocs.append(Alloc(node, s.ref, i, used[(s.ref, i)], d["ref"], round(take, 6), seg.avail, d["due"],
                            seg.gate))
        rem[d["ref"]] = round(rem[d["ref"]] - take, 6)

    for s, i in order:
        q = left[(s.ref, i)]
        avail = s.segs[i].avail
        while q > EPS:
            d = top(bydue, ptr_due)
            if d is None:
                break                          # what is left is excess supply
            if avail is not None and avail <= d["due"]:
                take = min(q, rem[d["ref"]])
                give(s, i, d, take)
            elif excess > EPS:
                take = min(q, excess)
                excess = round(excess - take, 6)
            else:
                d2 = top(byprio, ptr_prio)
                if d2 is None:
                    break
                take = min(q, rem[d2["ref"]])
                give(s, i, d2, take)
            used[(s.ref, i)] = round(used[(s.ref, i)] + take, 6)
            q = round(q - take, 6)
    if pol.share(node):
        allocs = _fair_share(allocs, by_ref, pol, node)
    if pol.improve(node):
        allocs = _improve(allocs, by_ref, pol, node)
    touched = set()
    for a in allocs:
        av.by_demand.setdefault((node, a.dref), []).append(a)
        av.by_supply.setdefault((node, a.sref), []).append(a)
        touched.add(a.dref)
    for ref in touched:
        lst = av.by_demand[(node, ref)]
        lst.sort(key=lambda a: (_key(a.avail), a.sref, a.seg, a.soff))
        pos = 0.0
        for a in lst:
            a.dpos = pos
            pos = round(pos + a.qty, 9)


def _split(a, dref, need, take, off):
    return Alloc(a.node, a.sref, a.seg, round(a.soff + off, 6), dref, round(take, 6), a.avail, need, a.gate)


def _fair_share(allocs, by_ref, pol, node):
    """Guide 18 "Allocating limited supplies": inside one allocation interval,
    the demands of one priority whose AllocationType is FairShare (in
    proportion to their quantity) or EqualShare (equal amounts) all receive
    the earliest available supply; each keeps the total it was allotted."""
    groups = {}
    for ref, d in by_ref.items():
        t = pol.alloc_type(d["peg"])
        if t in ("FairShare", "EqualShare"):
            groups.setdefault((d["prio"], pol.bucket(d["due"]), t), []).append(ref)
    for (_p, _b, kind), refs in groups.items():
        if len(refs) < 2:
            continue
        members = set(refs)
        pieces = sorted((a for a in allocs if a.dref in members), key=lambda a: (_key(a.avail), a.sref, a.soff))
        if not pieces:
            continue
        allocs = [a for a in allocs if a.dref not in members]
        rem = {r: 0.0 for r in refs}
        for a in pieces:
            rem[a.dref] = round(rem[a.dref] + a.qty, 6)
        weight = {r: (by_ref[r]["qty"] if kind == "FairShare" else 1.0) for r in refs}
        for a in pieces:
            left, off = a.qty, 0.0
            while left > EPS:
                active = [r for r in refs if rem[r] > EPS]
                if not active:
                    break
                w = sum(weight[r] for r in active) or float(len(active))
                gave = 0.0
                for r in active:
                    share = min(rem[r], left * (weight[r] / w if w else 1.0 / len(active)))
                    share = min(share, round(left - gave, 6))
                    if share <= EPS:
                        continue
                    allocs.append(_split(a, r, by_ref[r]["due"], share, off))
                    off = round(off + share, 6)
                    gave = round(gave + share, 6)
                    rem[r] = round(rem[r] - share, 6)
                left = round(left - gave, 6)
                if gave <= EPS:
                    break
    return allocs


def _improve(allocs, by_ref, pol, node):
    """Guide 18 "Improve on-time quantity by reallocating late supply"
    (PartType.OnTimeAllocationRule = ImproveWithTolerance)."""
    tol = {r: pol.tol_date(node, d["due"]) for r, d in by_ref.items()}
    keep, free, short = [], [], {}
    for a in allocs:
        if a.avail is None or a.avail > tol[a.dref]:
            free.append([a, 0.0, a.qty])               # alloc, offset used, qty left
            short[a.dref] = round(short.get(a.dref, 0.0) + a.qty, 6)
        else:
            keep.append(a)
    if not free:
        return allocs
    free.sort(key=lambda f: (_key(f[0].avail), f[0].sref, f[0].soff))
    if pol.commit_high(node):
        order = sorted(short, key=lambda r: (by_ref[r]["prio"], by_ref[r]["due"], r))
    else:
        order = sorted(short, key=lambda r: (by_ref[r]["due"], by_ref[r]["prio"], r))

    def take_from(f, r, want):
        q = min(want, f[2])
        keep.append(_split(f[0], r, by_ref[r]["due"], q, f[1]))
        f[1] = round(f[1] + q, 6)
        f[2] = round(f[2] - q, 6)
        return q

    for r in order:                                    # step 3: on time where possible
        while short[r] > EPS:
            cands = [f for f in free if f[2] > EPS and f[0].avail is not None and f[0].avail <= tol[r]]
            if not cands:
                break
            f = max(cands, key=lambda f: (f[0].avail, f[0].sref, f[0].soff))
            short[r] = round(short[r] - take_from(f, r, short[r]), 6)
    for r in order:                                    # step 4: the earliest free supply
        while short[r] > EPS:
            f = next((f for f in free if f[2] > EPS), None)
            if f is None:
                break
            short[r] = round(short[r] - take_from(f, r, short[r]), 6)
    return keep


# ---------------------------------------------------------------- compute

def _scope(res, roots):
    """``roots`` and every node they hand demand to, at any depth (the plan's
    own dependency map: dep[target] = the nodes whose result it read)."""
    out = {}
    for tgt, srcs in res.dep.items():
        for s in srcs:
            out.setdefault(s, set()).add(tgt)
    seen, stack = set(), [r for r in roots if r in res.nodes]
    while stack:
        n = stack.pop()
        if n in seen:
            continue
        seen.add(n)
        stack.extend(t for t in out.get(n, ()) if t not in seen)
    return seen


def compute(sc, res, today, roots=None):
    """The Availability of plan ``res`` (cached on it until a node result
    changes). ``roots`` (section 79.4, a CTP quote) limits the pass to those
    nodes and everything below them -- exact for them, since a node's answer
    depends only on its own supplies and demands and on its components'; not
    cached."""
    from time import perf_counter

    from engine.mrp import get_index

    key = None
    if roots is None:
        key = (len(res.nodes), hash(tuple(id(v) for v in res.nodes.values())), today)
        cached = getattr(res, "_available", None)
        if cached is not None and cached[0] == key:
            return cached[1]
    scope = res.nodes if roots is None else _scope(res, roots)
    t0 = perf_counter()
    ix = get_index(sc)
    pol = _Policy(sc, ix, today)
    cap = _Capacity(sc, ix, pol.pctx)
    av = Availability(today)
    av.capacity = cap.used
    av.capacity_rules = cap.rules
    # what every planned order handed down, read off the demand events the
    # children actually carry (substitution and allocation included):
    # order ref -> {(child node, demand ref there): qty}
    need_of, kids = {}, {}
    for n in scope:
        nr = res.nodes[n]
        for e in nr.events:
            if e.get("kind") not in ("demand", "unmet") or (e.get("qty") or 0.0) <= EPS:
                continue
            ref = str(e.get("ref") or "")
            parent = _parent_of(ref)
            if parent is None:
                continue
            k = (n, ref)
            slot = need_of.setdefault(_base(ref), {})
            slot[k] = round(slot.get(k, 0.0) + e["qty"], 9)
            kids.setdefault(parent, set()).add(n)
    for node in _bottom_up(set(scope), kids):
        nr = res.nodes[node]
        rows = {p["ref"]: p for p in nr.planned if p.get("exception") not in GAP_EXCEPTIONS}
        sup_list, planned = [], []
        oh = round(getattr(nr, "onhand", 0.0) or 0.0, 6)
        oh = round(max(0.0, oh - (getattr(nr, "scrap", 0.0) or 0.0)), 6)    # expired stock served nobody
        if oh > EPS:
            s = Supply(node, f"OH:{node}", "onhand", oh, today)
            s.segs = [Segment(today, oh, 0.0, (node, "onhand"))]
            sup_list.append(s)
        dem = {}
        for e in nr.events:
            k, q = e.get("kind"), e.get("qty") or 0.0
            if q <= EPS:
                continue
            if k == "receipt":
                ref = e.get("ref") or f"receipt:{node}:{e['date']}"
                dt = str(e.get("avail_date") or e["date"])[:10]          # section 79.1 resched date
                s = Supply(node, ref, "receipt", round(q, 6), dt)
                s.segs = [Segment(dt, round(q, 6), 0.0, (node, "receipt"))]
                sup_list.append(s)
            elif k == "planned":
                p = rows.get(e.get("ref"))
                if p is None:
                    continue
                s = Supply(node, p["ref"], "planned", round(q, 6), _own_date(p), lead=_lead(p), row=p)
                s.prio = pol.prio(p.get("peg"))
                if p.get("deferred_from"):
                    # section 79.2: the CTP schedule replaces the netting's deferral
                    need = str(p.get("need_date") or p["receipt_date"])[:10]
                    s.base_due = need
                    s.calc_start = max(today, _plus(need, -s.lead))
                else:
                    s.base_due = str(p["receipt_date"])[:10]
                    s.calc_start = str(p["release_date"])[:10]
                for ck, cq in need_of.get(p["ref"], {}).items():
                    s.comps[ck] = cq / s.qty if s.qty > EPS else 0.0
                planned.append(s)
                sup_list.append(s)
            elif k in ("demand", "unmet"):
                ref = e.get("ref") or f"demand:{node}:{e['date']}"
                cur = dem.get(ref)
                if cur is None:
                    is_top = _parent_of(ref) is None
                    peg = ref if is_top else e.get("peg")
                    cur = dem[ref] = {"ref": ref, "due": str(e["date"])[:10], "qty": 0.0,
                                      "prio": pol.prio(peg), "peg": peg, "top": is_top, "unmet": 0.0}
                # an unmet event (the netting planned no supply for it: an
                # allocation shortfall, a partial demand type) is still demand
                # here -- Maestro allots every demand, and late or excess
                # supply may still reach it
                cur["qty"] = round(cur["qty"] + q, 6)
                if k == "unmet":
                    cur["unmet"] = round(cur["unmet"] + q, 6)
                cur["due"] = min(cur["due"], str(e["date"])[:10])
        if planned:
            keys = cap.keys(node)
            incr = pol.incremental(node)
            # section 79.2: higher planning priority takes the constraint first
            for s in sorted(planned, key=lambda s: (s.prio, s.calc_start, s.ref)):
                mat = _material(av, s)
                if not incr:
                    mat = _collapse(mat)
                if keys:
                    _constrained(s, mat, keys, cap, today)
                else:
                    _unconstrained(s, mat, today)
        for s in sup_list:
            av.supplies[(node, s.ref)] = s
        for d in dem.values():
            av.demands[(node, d["ref"])] = d
        demands = [d for d in dem.values() if d["qty"] > EPS]
        segs = [(s, i) for s in sup_list for i in range(len(s.segs)) if s.segs[i].qty > EPS]
        if demands:
            _allot(av, node, segs, demands, pol)
        for d in dem.values():
            if d["top"]:
                av.tops[d["ref"]] = _top_summary(av, node, d)
    av.ms = round((perf_counter() - t0) * 1000, 1)
    if key is not None:
        res._available = (key, av)
    return av


def _top_summary(av, node, d):
    total = round(d["qty"], 6)
    segs = av.demand_segments(node, d["ref"])
    on_time = round(sum(q for a, q in segs if a is not None and a <= d["due"]), 6)
    avail = None if (not segs or any(a is None for a, _q in segs)) else max(a for a, _q in segs)
    gating_part = gating_node = gating_reason = gating_constraint = None
    if avail is None or avail > d["due"]:
        allocs = av.by_demand.get((node, d["ref"]), ())
        worst = max(allocs, key=lambda a: _key(a.avail), default=None)
        short_here = av.unsat.get((node, d["ref"]), 0.0) > EPS
        if worst is None or (short_here and worst.avail is not None):
            g = (node, "no_supply")
        else:
            g = worst.gate or (node, "plan")
        gating_node, gating_reason = g[0], g[1]
        gating_part = gating_node.partition("@")[0]
        if len(g) > 2 and g[2]:
            gating_constraint = g[2]
    late_days = None if avail is None else max(0, (_d(avail) - _d(d["due"])).days)
    part, _, site = node.partition("@")
    return {"demand": d["ref"], "node": node, "part": part, "site": site, "due": d["due"], "qty": total,
            "priority": d["prio"], "available_date": avail, "on_time_qty": on_time,
            "late_qty": round(total - on_time, 6), "late_days": late_days,
            "gating_part": gating_part, "gating_node": gating_node, "gating_reason": gating_reason,
            "gating_constraint": gating_constraint,
            "segments": [{"date": a, "qty": q} for a, q in _merge_segs(segs)]}


def _merge_segs(segs):
    out = []
    for a, q in sorted(segs, key=lambda t: _key(t[0])):
        if out and out[-1][0] == a:
            out[-1][1] = round(out[-1][1] + q, 6)
        else:
            out.append([a, round(q, 6)])
    return [tuple(x) for x in out]


# ---------------------------------------------------------------- pegging

def _row(top, level, node, sref, kind, qty, need, avail):
    late = avail is None or (need is not None and avail > need)
    return {"demand": top, "level": level, "node": node, "supply": sref, "kind": kind,
            "qty": round(qty, 6), "need_date": need, "available_date": avail, "late": bool(late)}


def consumed_for_demand(av, refs, max_rows=20000):
    """WhereConsumedForDemand (owner = IndependentDemand): for each top demand
    in ``refs``, every supply it consumed at every level --
    [{demand, level, node, supply, kind, qty, need_date, available_date, late}]."""
    out = []
    for ref in refs:
        t = av.tops.get(ref)
        if t is None:
            continue
        node = t["node"]
        for a in av.by_demand.get((node, ref), ()):
            _down(av, ref, a, a.qty, 0.0, 0, out, max_rows)
        short = av.unsat.get((node, ref), 0.0)
        if short > EPS:
            out.append(_row(ref, 0, node, NONE_REF, "none", short, t["due"], None))
        if len(out) >= max_rows:
            break
    return out


def _down(av, top, a, take, off, level, out, max_rows):
    """Emit ``take`` units of allotment ``a`` (from ``off`` inside it) and
    follow a planned order down into its components."""
    if len(out) >= max_rows or level > MAX_LEVELS:
        return
    s = av.supplies.get((a.node, a.sref))
    out.append(_row(top, level, a.node, a.sref, s.kind if s else "?", take, a.need, a.avail))
    if s is None or s.kind != "planned" or not s.comps:
        return
    lo = s.segs[a.seg].u0 + a.soff + off
    hi = lo + take
    for (child, dref), ratio in s.comps.items():
        _slice(av, top, child, dref, lo * ratio, hi * ratio, level + 1, out, max_rows)


def _slice(av, top, node, dref, lo, hi, level, out, max_rows):
    for a in av.by_demand.get((node, dref), ()):
        x, y = max(lo, a.dpos), min(hi, a.dpos + a.qty)
        if y - x > EPS:
            _down(av, top, a, y - x, x - a.dpos, level, out, max_rows)
    short = av.unsat.get((node, dref), 0.0)
    if short > EPS:
        got = sum(a.qty for a in av.by_demand.get((node, dref), ()))
        x, y = max(lo, got), min(hi, got + short)
        if y - x > EPS:
            need = av.demands.get((node, dref), {}).get("due")
            out.append(_row(top, level, node, NONE_REF, "none", y - x, need, None))


def late_supply(av, refs):
    """LateSupply (guide 18): the consumed supplies of each demand that are
    available after their need date (or never)."""
    return [r for r in consumed_for_demand(av, refs) if r["late"]]


def where_consumed(av, node, supply=None, max_rows=20000):
    """WhereConsumed (owner = the part @ site): the top demands each supply of
    ``node`` (or only ``supply``) ends up serving, through every level --
    [{supply, node, demand, qty, level, available_date, need_date}]."""
    out = []
    keys = sorted(k for k in av.by_supply if k[0] == node and (supply is None or k[1] == supply))
    for k in keys:
        for a in av.by_supply[k]:
            _up(av, k[1], node, a, a.dpos, a.dpos + a.qty, 0, out, max_rows)
            if len(out) >= max_rows:
                return out
    return out


def _up(av, sref, snode, a, lo, hi, level, out, max_rows):
    """Units [lo, hi) of demand ``a.dref`` at ``a.node`` (positions in its
    availability order) -> the top demands they serve."""
    if len(out) >= max_rows or level > MAX_LEVELS:
        return
    d = av.demands.get((a.node, a.dref))
    parent = _parent_of(a.dref)
    if d is None or d["top"] or parent is None:
        out.append({"supply": sref, "node": snode, "demand": a.dref, "qty": round(hi - lo, 6),
                    "level": level, "available_date": a.avail, "need_date": a.need})
        return
    po = _base(a.dref)
    ps = av.supplies.get((parent, po))
    ratio = ps.comps.get((a.node, a.dref)) if ps is not None else None
    if not ratio:
        return
    # positions inside the demand at the child -> units of the parent order
    # (the order's units follow its segments in availability order)
    plo, phi = lo / ratio, hi / ratio
    for i, seg in enumerate(ps.segs):
        x, y = max(plo, seg.u0), min(phi, seg.u0 + seg.qty)
        if y - x <= EPS:
            continue
        s_lo, s_hi = x - seg.u0, y - seg.u0
        for pa in av.by_supply.get((parent, po), ()):
            if pa.seg != i:
                continue
            ax, ay = max(s_lo, pa.soff), min(s_hi, pa.soff + pa.qty)
            if ay - ax <= EPS:
                continue
            _up(av, sref, snode, pa, pa.dpos + (ax - pa.soff), pa.dpos + (ay - pa.soff), level + 1, out,
                max_rows)
