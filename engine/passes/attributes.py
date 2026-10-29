"""Attribute-based planning (CONTRACTS.md section 74).

Two halves:

* ``Rules``: the enabled AttributeMap rows, parsed once per light epoch
  (``build_rules``) -- which demand attribute names exist, what a demand's
  attribute signature requires of a supply, the processing weight, and the
  per-rule syntax errors the API reports.
* ``net(ctx)``: the net pass's attribute path. Instead of one projected
  balance swept day by day, the node keeps supply lots (each OnHand row, each
  receipt, each planned order's excess) and serves its demands one by one,
  most restricted first; a shortfall becomes a planned order from the first
  PartSource whose attributes qualify.

Vocabulary: a *signature* (``attr`` on an event) is the demand's values on the
rules' From names, written ``name=value; name=value`` in name order ("" = an
unattributed demand). Dependent demand inherits the signature of the planned
order it comes from, which is how attributes travel down the structure.
"""
from datetime import date

from engine.passes.context import EPS, KIND_ORDER, Row, num, to_date

# rule weights (section 74.2); the negation weight is our call -- the vendor
# table leaves that cell empty
W_SINGLE, W_RANGE, W_NOT = 1.0, 0.5, 0.25

# attribute names that spell a column differently on one table
_ALIASES = {("ForecastDetail", "customer"): "CustomerId",
            ("PartSource", "supplier"): "SupplierId"}


def clean_name(name):
    """``xyz::Foundry`` -> ``Foundry`` (the namespace prefix carries no meaning here)."""
    s = str(name or "").strip()
    if "::" in s:
        s = s.rsplit("::", 1)[1]
    return s.strip()


def column_of(sc, table, name):
    """The column of ``table`` an attribute ``name`` reads (case-insensitive,
    with the aliases above), or None when the attribute is not enabled there."""
    from data.schema import SCHEMA

    n = clean_name(name).lower()
    if not n:
        return None
    alias = _ALIASES.get((table, n))
    cols = SCHEMA.get(table) or ()
    if alias and alias in cols:
        return alias
    for c in cols:
        if c.lower() == n:
            return c
    return None


def _blank(v):
    return v is None or (isinstance(v, str) and v.strip() == "")


def _text(v):
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    return str(v).strip()


def _scalar(s):
    """('n', float) | ('d', iso) | None for one comparison operand."""
    s = str(s).strip()
    try:
        return ("n", float(s))
    except ValueError:
        pass
    if len(s) >= 10:
        try:
            return ("d", date.fromisoformat(s[:10]).isoformat())
        except ValueError:
            pass
    return None


def _as(kind, v):
    """``v`` read as the operand kind, or None when it cannot be."""
    if kind == "n":
        try:
            return float(v)
        except (TypeError, ValueError):
            return None
    s = str(v).strip()[:10]
    try:
        return date.fromisoformat(s).isoformat()
    except ValueError:
        return None


class Rule:
    __slots__ = ("id", "type", "from_name", "from_value", "to_name", "raw", "kind", "values",
                 "op", "lo", "hi", "weight", "supply", "forecast", "enabled", "errors")

    def __init__(self, row, types):
        self.id = str(row.get("id"))
        self.type = "" if _blank(row.get("Type")) else _text(row.get("Type"))
        self.from_name = clean_name(row.get("FromAttributeName"))
        self.from_value = None if _blank(row.get("FromAttributeValue")) else _text(row.get("FromAttributeValue"))
        self.to_name = clean_name(row.get("ToAttributeName"))
        self.raw = "" if _blank(row.get("ToAttributeValue")) else str(row.get("ToAttributeValue")).strip()
        en = row.get("Enabled")
        self.enabled = _blank(en) or str(en).strip().upper() not in ("N", "NO", "0", "FALSE")
        self.errors = []
        self.values, self.op, self.lo, self.hi = (), None, None, None
        self._parse()
        trow = types.get(self.type) or types.get(str(self.type)) or {}

        def yn(col, default):
            v = trow.get(col)
            return default if _blank(v) else str(v).strip().upper() != "N"

        self.supply = yn("supply_selection", True)
        self.forecast = yn("forecast_consumption", False)
        w = num(row.get("Weight"), 0.0)
        if w:
            self.weight = w
        elif self.kind in ("cmp", "range"):
            self.weight = W_RANGE
        elif self.kind == "not":
            self.weight = W_NOT
        elif self.kind == "in" and len(self.values) > 1:
            self.weight = 1.0 / len(self.values)
        else:
            self.weight = W_SINGLE
        if not self.from_name:
            self.errors.append("FromAttributeName is blank")
        if self.supply and not self.to_name:
            self.errors.append("ToAttributeName is blank")

    def _parse(self):
        s = self.raw
        if not s:
            self.kind = "same"                    # universal: supply value == demand value
            return
        if s.startswith("<>"):
            self.kind = "not"
            self.values = tuple(v.strip() for v in s[2:].split(",") if v.strip())
            if not self.values:
                self.errors.append("<> needs a value")
            return
        for op in ("<=", ">=", "<", ">"):
            if s.startswith(op):
                self.kind, self.op = "cmp", op
                self.lo = _scalar(s[len(op):])
                if self.lo is None:
                    self.errors.append(f"{op} needs a number or an ISO date")
                return
        if ".." in s:
            a, _, b = s.partition("..")
            lo, hi = _scalar(a), _scalar(b)
            self.kind = "range"
            if lo is None or hi is None or lo[0] != hi[0]:
                self.errors.append("a..b needs two numbers or two ISO dates")
            else:
                self.lo, self.hi = lo, hi
            return
        self.kind = "in"
        self.values = tuple(v.strip() for v in s.split(",") if v.strip())

    @property
    def usable(self):
        return self.enabled and not self.errors

    def applies(self, dval):
        """Does a demand with value ``dval`` on the From name fall under the rule?"""
        if _blank(dval):
            return False
        return self.from_value is None or _text(dval) == self.from_value

    def test(self, sval, dval):
        """Does a non-blank supply value ``sval`` satisfy the rule for a demand
        whose From value is ``dval``?"""
        k = self.kind
        if k == "same":
            return _text(sval) == _text(dval)
        if k == "in":
            return _text(sval) in self.values
        if k == "not":
            return _text(sval) not in self.values
        if k == "cmp":
            v = _as(self.lo[0], sval)
            if v is None:
                return False
            ref = self.lo[1]
            return {"<": v < ref, "<=": v <= ref, ">": v > ref, ">=": v >= ref}[self.op]
        v = _as(self.lo[0], sval)
        return v is not None and self.lo[1] <= v <= self.hi[1]

    def to_dict(self):
        return {"id": self.id, "type": self.type, "from": self.from_name, "from_value": self.from_value,
                "to": self.to_name, "to_value": self.raw, "kind": self.kind, "enabled": self.enabled,
                "weight": round(self.weight, 6), "supply_selection": self.supply,
                "forecast_consumption": self.forecast, "usable": self.usable, "errors": list(self.errors)}


def parse_sig(sig):
    """``name=value; name=value`` -> {name: value}."""
    out = {}
    if not sig:
        return out
    for part in str(sig).split("; "):
        k, eq, v = part.partition("=")
        if eq:
            out[k] = v
    return out


def make_sig(pairs):
    return "; ".join(f"{k}={pairs[k]}" for k in sorted(pairs))


class Rules:
    """The usable AttributeMap rules of a scenario (section 74.1)."""

    def __init__(self, rules):
        self.all = rules
        usable = [r for r in rules if r.usable]
        self.supply_rules = [r for r in usable if r.supply]
        self.fc_rules = [r for r in usable if r.forecast]
        self.from_names = sorted({r.from_name for r in usable})
        self.fc_names = sorted({r.from_name for r in self.fc_rules})
        self._req = {}
        self._w = {}
        self._cols = {}

    @property
    def active(self):
        return bool(self.from_names)

    def column(self, sc, table, name):
        key = (table, name)
        hit = self._cols.get(key, 0)
        if hit == 0:
            hit = self._cols[key] = column_of(sc, table, name)
        return hit

    def sig_of_row(self, sc, table, idx, names=None):
        """The signature of one demand row on ``names`` (default every From name)."""
        pairs = {}
        for n in (self.from_names if names is None else names):
            col = self.column(sc, table, n)
            if col is None:
                continue
            v = sc.get(table, idx, col)
            if not _blank(v):
                pairs[n] = _text(v)
        return make_sig(pairs)

    def fc_sig(self, sig):
        """The part of a signature the forecast-consumption rules look at."""
        if not sig:
            return ""
        p = parse_sig(sig)
        return make_sig({k: v for k, v in p.items() if k in self.fc_names})

    def requirement(self, sig):
        """((rule, demand value), ...) a demand of signature ``sig`` must meet."""
        hit = self._req.get(sig)
        if hit is None:
            p = parse_sig(sig)
            hit = tuple((r, p[r.from_name]) for r in self.supply_rules
                        if r.from_name in p and r.applies(p[r.from_name]))
            self._req[sig] = hit
        return hit

    def weight(self, sig):
        hit = self._w.get(sig)
        if hit is None:
            hit = self._w[sig] = round(sum(r.weight for r, _v in self.requirement(sig)), 9)
        return hit

    def eligible(self, sc, req, table, idx):
        """Does supply row ``idx`` of ``table`` meet requirement ``req``? A
        blank value, or a table the attribute is not enabled on, matches."""
        if not req:
            return True
        if table is None or idx is None:
            return True
        for rule, dval in req:
            col = self.column(sc, table, rule.to_name)
            if col is None:
                continue
            v = sc.get(table, idx, col)
            if _blank(v):
                continue
            if not rule.test(v, dval):
                return False
        return True


def build_rules(sc, ctl):
    """Rules of the scenario, or None when no AttributeMap row is usable (the
    engine then never takes the attribute path)."""
    if not sc.has_table("AttributeMap"):
        return None
    types = (ctl or {}).get("AttributeMapType") or {}
    rules = [Rule(sc.row_dict("AttributeMap", i), types) for i in sc.rows("AttributeMap")]
    rules.sort(key=lambda r: r.id)
    out = Rules(rules)
    return out if out.active else None


def all_rules(sc, ctl):
    """Every AttributeMap row parsed, usable or not (for the API)."""
    if not sc.has_table("AttributeMap"):
        return []
    types = (ctl or {}).get("AttributeMapType") or {}
    rules = [Rule(sc.row_dict("AttributeMap", i), types) for i in sc.rows("AttributeMap")]
    rules.sort(key=lambda r: r.id)
    return rules


# =============================================================================
# forecast consumption by attribute (section 74.4, shape pass)
# =============================================================================

def consume_by_attr(ctx, rules, ceiling, orders):
    """(casd rows, events) like ``engine.demand.consume`` but per signature:
    attributed orders eat the ceiling of their own signature first and, with
    PartType.AttributeFlowToCommon = Forecast, then the common ceiling."""
    from engine.demand import consume, month_of

    sc, ix, node = ctx.sc, ctx.ix, ctx.node
    names = rules.fc_names
    attributed = {}
    total_attr = {}
    for m, entries in ((getattr(ix, "conv", None) or {}).get("customers", {}).get(node) or {}).items():
        for e in entries:
            idx = sc.idx_of("ForecastDetail", e.get("id")) if e.get("id") is not None else None
            if idx is None:
                continue
            s = rules.sig_of_row(sc, "ForecastDetail", idx, names)
            if s:
                q = round(num(e.get("qty")), 6)
                g = attributed.setdefault(s, {})
                g[m] = round(g.get(m, 0.0) + q, 6)
                total_attr[m] = round(total_attr.get(m, 0.0) + q, 6)
    if sc.has_table("IndependentDemand"):
        from engine.policy import resolve
        for i in ix.demands.get(node, ()):
            row = Row(sc, "IndependentDemand", i)
            if resolve("DemandType.ProcessingRule", order_row=row, ctx=ctx) != "SalesForecast":
                continue
            s = rules.sig_of_row(sc, "IndependentDemand", i, names)
            if not s:
                continue
            m = str(sc.get("IndependentDemand", i, "DueDate"))[:7]
            q = round(num(sc.get("IndependentDemand", i, "Quantity")), 6)
            g = attributed.setdefault(s, {})
            g[m] = round(g.get(m, 0.0) + q, 6)
            total_attr[m] = round(total_attr.get(m, 0.0) + q, 6)
    common = {m: round(q - total_attr.get(m, 0.0), 6) for m, q in ceiling.items()}
    by_sig = {}
    for e in orders:
        by_sig.setdefault(e.get("fcattr") or "", []).append(e)
    flow = ctx.attr_flow
    merged = {}

    def add(r, real_orders, with_over):
        m = r["month"]
        t = merged.setdefault(m, {"month": m, "ceiling": 0.0, "orders": 0.0, "consumed": 0.0,
                                  "remaining": 0.0, "over": 0.0})
        t["ceiling"] = round(t["ceiling"] + r["ceiling"], 6)
        t["orders"] = round(t["orders"] + real_orders.get(m, 0.0), 6)
        t["consumed"] = round(t["consumed"] + r["consumed"], 6)
        t["remaining"] = round(t["remaining"] + r["remaining"], 6)
        if with_over:
            t["over"] = round(t["over"] + r["over"], 6)

    def month_sum(evs):
        out = {}
        for e in evs:
            m = month_of(e["date"])
            out[m] = round(out.get(m, 0.0) + e["qty"], 6)
        return out

    fc_events = []
    leftovers = []
    for s in sorted((set(attributed) | set(by_sig)) - {""}):
        evs = by_sig.get(s, [])
        c = consume(attributed.get(s, {}), evs, node, before=ctx.before, after=ctx.after,
                    order=ctx.cons_order)
        real = month_sum(evs)
        for r in c["rows"]:
            add(r, real, not flow)
            if flow and r["over"] > EPS:
                leftovers.append({"date": f"{r['month']}-01", "kind": "demand", "qty": r["over"],
                                  "ref": f"LEFT:{s}:{r['month']}"})
        for e in c["events"]:
            if str(e.get("ref") or "").startswith("FC:"):
                ref = f"{e['ref']}#{s}"
                ev = dict(e, ref=ref, peg=ref)
                if rules.requirement(s):
                    ev["attr"] = s       # the remaining stream forecast is restricted like its orders
                fc_events.append(ev)
    plain = by_sig.get("", [])
    c = consume(common, plain + leftovers, node, before=ctx.before, after=ctx.after, order=ctx.cons_order)
    real = month_sum(plain)
    for r in c["rows"]:
        add(r, real, True)
    for e in c["events"]:
        if str(e.get("ref") or "").startswith("FC:"):
            fc_events.append(e)
    rows = [merged[m] for m in sorted(merged)]
    return rows, list(orders) + fc_events


# =============================================================================
# the net pass's attribute path (section 74.3)
# =============================================================================

def wants_attr_path(ctx):
    rules = ctx.attr_rules
    if rules is None:
        return False
    if ctx.attr_rule:
        return True
    return any(e.get("attr") for e in ctx.events)


class _Lot:
    __slots__ = ("ref", "kind", "date", "qty", "table", "idx", "origin")

    def __init__(self, ref, kind, d, qty, table=None, idx=None, origin=None):
        self.ref, self.kind, self.date, self.qty = ref, kind, d, qty
        self.table, self.idx, self.origin = table, idx, origin


def _source_order(ctx):
    """The node's PartSource rows ranked Priority, then row id."""
    sc = ctx.sc
    rows = list(ctx.ix.sources.get(ctx.node, ()))
    rows.sort(key=lambda i: (num(sc.get("PartSource", i, "Priority"), 1.0), str(sc.get("PartSource", i, "id"))))
    return rows


def net(ctx):
    """Fill out / planned / safety_series / safety_pre / attr_alloc on the
    attribute path; returns ``ev_by_ref`` for the deferral tail of net.run."""
    from engine.passes.net import _days, _safety_fn, lot_size, schedule_order
    from engine.policy import resolve

    sc, ix, node = ctx.sc, ctx.ix, ctx.node
    rules = ctx.attr_rules
    check = ctx.attr_rule
    excess_use = ctx.attr_excess_use
    today_d = ctx.today_date()
    waive = ctx.mls_release_early

    lots = []
    neg_onhand = 0.0
    for i in ix.onhand._idxs(node):
        q = round(num(sc.get("OnHand", i, "Quantity")), 6)
        if q > EPS:
            lots.append(_Lot(f"OH:{sc.get('OnHand', i, 'id')}", "onhand", "", q, "OnHand", i))
        elif q < -EPS:
            neg_onhand = round(neg_onhand - q, 6)
    demands = []
    for ev in ctx.events:
        k = ev["kind"]
        if k == "receipt":
            srow = ev.get("srow")
            lots.append(_Lot(ev.get("ref") or "", "receipt", ev["date"], ev["qty"],
                             "ScheduledReceipt" if srow is not None else None, srow))
        elif k == "demand" and ev["qty"] > EPS:
            demands.append(ev)
    if neg_onhand > EPS:
        # a negative on-hand row is owed stock: an unattributed demand today
        demands.append({"date": ctx.today, "kind": "demand", "qty": neg_onhand,
                        "ref": f"OHNEG:{node}", "peg": None})

    default_prio = 100

    def key(ev):
        s = ev.get("attr") or ""
        w = rules.weight(s) if check else 0.0
        prio = ev.get("prio", default_prio) if ctx.commit_high else 0
        return (prio, -w, ev["date"], KIND_ORDER.get(ev["kind"], 2), ev.get("ref") or "")

    demands.sort(key=key)
    primary_rows = _source_order(ctx)
    planned, alloc, out_extra = [], [], []
    ev_by_ref = {}
    seq = 0
    days_all = _days(ctx.events, lambda e: "")
    target, safety_pre = _safety_fn(ctx, days_all, today_d)

    def eligible_lot(lot, sig, req):
        if not check:
            return True
        if lot.origin is not None and lot.origin != sig:
            return False
        return rules.eligible(sc, req, lot.table, lot.idx)

    def pick_source(sig, req, day):
        """(sidx, is_primary) of the source a new order for ``sig`` comes
        from, or (None, None) when no source qualifies."""
        std = ctx.source_on(day)[0] if ctx.source_eff else ctx.sidx
        if not check or not req or not primary_rows:
            return std, True
        cands = [i for i in primary_rows if not ctx.source_eff or ctx.source_effective(i, day)]
        if std is not None and std in cands:
            cands.remove(std)
            cands.insert(0, std)
        for i in cands:
            if rules.eligible(sc, req, "PartSource", i):
                return i, i == std
        return None, None

    cap = int(num(resolve("GlobalSetting.MaxPlannedOrders", ctx=ctx), 0))

    def raise_order(day, need, sig, req, peg, pev, tgt):
        nonlocal seq
        day_d = to_date(day)
        real = [p for p in planned if p.get("exception") != "attribute"]
        if cap > 0 and seq >= cap and real:
            # GlobalSetting.MaxPlannedOrders: the last row absorbs the shortfall,
            # as on the day sweep (exception max_orders)
            last = real[-1]
            q = round(need, 6)
            last["qty"] = round(last["qty"] + q, 6)
            last["swallowed"] = last.get("swallowed", 0) + 1
            if not last.get("exception"):
                last["exception"] = "max_orders"
            ev = ev_by_ref.get(last["ref"])
            if ev is not None:
                ev["qty"] = last["qty"]
            lot = _Lot(last["ref"], "planned", last["receipt_date"], q)
            return lot, q
        sidx, is_primary = pick_source(sig, req, day)
        if is_primary is None:
            po = f"PO:{node}:{seq}"
            seq += 1
            planned.append({"node": node, "qty": round(need, 6), "receipt_date": day, "release_date": day,
                            "late_days": 0, "peg": peg, "ref": po, "exception": "attribute",
                            "safety_target": tgt, "need": round(need, 6), "need_date": day,
                            **({"attr": sig} if sig else {})})
            return None, 0.0
        if is_primary:
            q = lot_size(need, ctx.min_q, ctx.mult_q)
            lead = None
            yld = None
        else:
            srow = Row(sc, "PartSource", sidx)
            mn = num(resolve("PartSource.MinimumQty", source_row=srow, ctx=ctx), 0.0)
            ml = num(resolve("PartSource.MultipleQty", source_row=srow, ctx=ctx), 0.0)
            q = lot_size(need, mn, ml)
            lead, yld = ctx.source_params(sidx)
        waived = bool(waive) and peg in waive
        receipt_d, exc = day_d, ""
        if ctx.fence is not None and day_d < ctx.fence and not waived:
            receipt_d, exc = ctx.fence, "frozen"
        receipt_iso = receipt_d.isoformat()
        slt_ok = pev is None or pev.get("slt", True)
        rel, late, lead_days, _clamp = schedule_order(ctx, today_d, receipt_iso, receipt_d, day_d, slt_ok, lead)
        po = f"PO:{node}:{seq}"
        seq += 1
        row = {"node": node, "qty": q, "receipt_date": receipt_iso, "release_date": rel.isoformat(),
               "late_days": late, "peg": peg, "ref": po, "exception": exc, "safety_target": tgt,
               "need": round(need, 6), "need_date": day, "lead_days": lead_days}
        due_iso = pev.get("due") if pev is not None else None
        if due_iso:
            row["request_late_days"] = late
            row["late_days"] = max(0, late - (to_date(due_iso) - day_d).days)
        if sig:
            row["attr"] = sig
        if not is_primary:
            row["source"] = str(sc.get("PartSource", sidx, "id"))
            row["source_type"] = str(sc.get("PartSource", sidx, "Type") or "")
            row["yield"] = yld
        planned.append(row)
        ev = {"date": receipt_iso, "kind": "planned", "qty": q, "ref": po, "peg": peg}
        ev_by_ref[po] = ev
        out_extra.append(ev)
        origin = None if (excess_use or not check) else sig
        return _Lot(po, "planned", receipt_iso, q, "PartSource" if sidx is not None else None, sidx,
                    origin), q

    served = {}                  # need day -> served demand quantity
    supply_by_day = {}           # need day -> planned quantity counted on that day
    for ev in demands:
        sig = ev.get("attr") or ""
        req = rules.requirement(sig) if check else ()
        need = ev["qty"]
        day = ev["date"]
        cands = [lot for lot in lots if lot.qty > EPS and lot.date <= day and eligible_lot(lot, sig, req)]
        cands.sort(key=lambda lot: (lot.date, lot.ref), reverse=True)
        for lot in cands:
            if need <= EPS:
                break
            take = round(min(need, lot.qty), 6)
            lot.qty = round(lot.qty - take, 6)
            need = round(need - take, 6)
            alloc.append({"node": node, "demand_ref": ev.get("ref"), "attr": sig, "supply_ref": lot.ref,
                          "supply_kind": lot.kind, "date": lot.date or ctx.today, "qty": take})
        got = round(ev["qty"] - need, 6)
        if need > EPS and ctx.plan_node:
            lot, q = raise_order(day, need, sig, req, ev.get("peg"), ev, target_at(days_all, target, day))
            if lot is not None:
                take = round(min(need, q), 6)
                lot.qty = round(q - take, 6)
                alloc.append({"node": node, "demand_ref": ev.get("ref"), "attr": sig, "supply_ref": lot.ref,
                              "supply_kind": "planned", "date": lot.date, "qty": take})
                got = round(got + take, 6)
                supply_by_day[day] = round(supply_by_day.get(day, 0.0) + q, 6)
                if lot.qty > EPS:
                    lots.append(lot)
        served[day] = round(served.get(day, 0.0) + got, 6)

    # safety stock: the whole node's projected balance, demand already served
    series = {}
    if ctx.plan_node:
        rec_by_day = {}
        for ev in ctx.events:
            if ev["kind"] == "receipt":
                rec_by_day[ev["date"]] = round(rec_by_day.get(ev["date"], 0.0) + ev["qty"], 6)
        days = sorted(set(d[0] for d in days_all) | set(served) | set(supply_by_day))
        bal = round(sum(num(sc.get("OnHand", i, "Quantity")) for i in ix.onhand._idxs(node)), 6)
        for day in days:
            bal = round(bal + rec_by_day.get(day, 0.0) + supply_by_day.get(day, 0.0) - served.get(day, 0.0), 6)
            tgt = target_at(days_all, target, day)
            series[day] = tgt
            gap = tgt - bal
            if gap > EPS:
                lot, q = raise_order(day, gap, "", (), None, None, tgt)
                if lot is not None:
                    bal = round(bal + q, 6)
    else:
        for d in days_all:
            series[d[0]] = target_at(days_all, target, d[0])

    out = [e for e in ctx.events] + out_extra
    out.sort(key=lambda e: (e["date"], KIND_ORDER.get(e["kind"], 1), e.get("ref") or ""))
    ctx.out = out
    ctx.planned = planned
    ctx.safety_series = series
    ctx.safety_pre = safety_pre
    ctx.scrap = 0.0
    ctx.attr_alloc = alloc
    return ev_by_ref


def target_at(days_all, target, day):
    """The safety target in force on ``day``: the target of the last event day
    on or before it (the first event day's before any; 0 with no event day)."""
    from bisect import bisect_right

    if not days_all:
        return 0.0
    keys = [d[0] for d in days_all]
    k = bisect_right(keys, day) - 1
    return target(max(0, k))
