"""CD -> JD converter rules (CONTRACTS.md §56.4), the business rules Maestro's
``90 Non-C651 Calculator and Converter`` workbook applies on top of the plain
conversion, as post-processing of the DemandAllocation rows §56.1 produced.

Every rule is a ConversionPolicy knob whose default is Off, so an unconfigured
policy reproduces §56.1 exactly. The rules run in the workbook's order:

  1. customer filter      Customer.InOut = "Out" drops the customer's demand
                          (workbook: ``0.4 LKP:Customer`` In/Out flag)
  2. lead shift           the allocation month moves earlier by the JDP's
                          FixedLeadTime (``0.5 ForecastDetail_CD to JD``:
                          Date = Original Date - FixedLT, "CoWoS in" logic)
  3. tail extend          the last month with demand is repeated for the N
                          following months (``Push MaxJD to Absent Months``),
                          N fixed (LastMonth) or the SNP chain's longest lead
                          time in months (``Push MaxJD as per SNP MaxLT``)
  4. actualization        months before the cutoff take the orders booked on
                          the SNP instead of the forecast (``JDCurrent
                          Actualization``: FD Quantity -> ID Quantity)

and two publish-time expansions (``expand_publish_rows``):

  5. day split            a month's forecast row becomes one row per calendar
                          day (``0.9 FD: Date Split`` .. ``0.12 DailyWFSplit``)
  6. RHJD copy            the published rows are written a second time under
                          another category (``JD to RHJD``)

Rows the AM already edited (UpdatedBy set) are left alone by 2 and 4; a
rule that changes a row says so in ``Note`` so the Demand page shows it.
"""
from __future__ import annotations

import calendar
import math
from datetime import date, timedelta

EPS = 1e-9


def _num(v, default=None):
    if v is None or v == "":
        return default
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


def _month_add(month, k):
    y, m = int(month[:4]), int(month[5:7])
    m += k
    y += (m - 1) // 12
    m = (m - 1) % 12 + 1
    return f"{y:04d}-{m:02d}"


def _month_shift_days(month, days):
    """The month that the first day of ``month`` minus ``days`` falls in."""
    d = date(int(month[:4]), int(month[5:7]), 1) - timedelta(days=int(days))
    return f"{d.year:04d}-{d.month:02d}"


def _month_end(month):
    y, m = int(month[:4]), int(month[5:7])
    return f"{month}-{calendar.monthrange(y, m)[1]:02d}"


def _note(row, text):
    row["Note"] = f"{row['Note']}; {text}" if row.get("Note") else text


# ------------------------------------------------------------------ lookups

def customer_out(sc):
    """Customers whose Customer.InOut says Out."""
    out = set()
    if sc.has_table("Customer") and "InOut" in sc.store.tables["Customer"].cols:
        for i in sc.rows("Customer"):
            if str(sc.get("Customer", i, "InOut") or "").strip().lower() == "out":
                cid = sc.get("Customer", i, "Id") or sc.get("Customer", i, "id")
                if cid is not None:
                    out.add(str(cid))
    return out


def lead_days_by_part(sc):
    """part name -> longest FixedLeadTime over its PartSource rows (any site)."""
    out = {}
    if sc.has_table("PartSource"):
        for i in sc.rows("PartSource"):
            name = sc.get("PartSource", i, "PartName")
            lt = _num(sc.get("PartSource", i, "FixedLeadTime"), 0.0) or 0.0
            if name is not None and lt > out.get(name, 0.0):
                out[name] = lt
    return out


def orders_by_snp_month(sc):
    """(SNP name, YYYY-MM) -> sum of IndependentDemand.Quantity at every site."""
    out = {}
    if sc.has_table("IndependentDemand"):
        for i in sc.rows("IndependentDemand"):
            name = sc.get("IndependentDemand", i, "PartName")
            due = str(sc.get("IndependentDemand", i, "DueDate") or "")[:7]
            if name is None or len(due) != 7:
                continue
            out[(name, due)] = out.get((name, due), 0.0) + (_num(sc.get("IndependentDemand", i, "Quantity"), 0.0) or 0.0)
    return out


# -------------------------------------------------------------------- rules

def apply_rules(sc, policy, rows, warnings, today, existing=None, rounding=None):
    """Post-process the §56.1 rows in place-order; returns (rows, stats)."""
    from engine.conversion import round_wafers

    existing = existing or {}
    rounding = rounding or policy.get("rounding", "Up")
    stats = {"customer_out": 0, "lead_shifted": 0, "tail_rows": 0, "actualized": 0}

    # 1. customer filter
    if policy.get("customer_filter", "All") == "InOnly":
        outs = customer_out(sc)
        kept = []
        for r in rows:
            if str(r.get("CustomerId")) in outs:
                stats["customer_out"] += 1
                warnings.append({"id": r["CustomerDemandId"], "code": "customer_out", "customer": r["CustomerId"]})
                continue
            kept.append(r)
        rows = kept

    # 2. lead shift: AllocMonth = month of (first day of Month - JDP FixedLT days)
    if policy.get("lead_shift_rule", "Off") == "FixedLT":
        lead = lead_days_by_part(sc)
        for r in rows:
            if r.get("UpdatedBy"):
                continue
            days = lead.get(r.get("JDP"), 0.0)
            if days > 0:
                new_month = _month_shift_days(r["Month"], days)
                if new_month != r["AllocMonth"]:
                    r["AllocMonth"] = new_month
                    _note(r, f"lead_shift -{int(days)}d from {r['Month']}")
                    stats["lead_shifted"] += 1

    # 3. tail extend: repeat the last month's allocation for N following months
    rule = policy.get("tail_extend_rule", "Off")
    if rule in ("LastMonth", "SNPLeadTime"):
        n_fixed = int(_num(policy.get("tail_extend_months"), 0) or 0)
        lead = lead_days_by_part(sc) if rule == "SNPLeadTime" else {}
        groups = {}
        for r in rows:
            groups.setdefault((r["CustomerId"], r["SNP"], r["JDP"]), []).append(r)
        added = []
        for (cust, snp, jdp), grp in groups.items():
            have = {r["AllocMonth"] for r in grp}
            last = max(grp, key=lambda r: r["AllocMonth"])
            if rule == "SNPLeadTime":
                days = max(lead.get(snp, 0.0), lead.get(jdp, 0.0))
                n = int(math.ceil(days / 30.0 - EPS)) if days > 0 else 0
            else:
                n = n_fixed
            for k in range(1, n + 1):
                m = _month_add(last["AllocMonth"], k)
                if m in have:
                    continue
                key = f"{last['id']}|+{k}"
                prev = existing.get(key)
                row = dict(last)
                row.update({"id": key, "Month": m, "AllocMonth": m, "Note": f"tail_extend +{k} from {last['AllocMonth']}",
                            "Status": "Draft", "UpdatedBy": ""})
                if prev is not None:
                    row["AllocatedQty"] = _num(prev["AllocatedQty"], row["AllocatedQty"])
                    row["AllocMonth"] = prev["AllocMonth"] or m
                    row["Note"] = prev["Note"]
                    row["UpdatedBy"] = prev["UpdatedBy"]
                added.append(row)
                have.add(m)
        rows = rows + added
        stats["tail_rows"] = len(added)

    # 4. actualization: months fully before the cutoff take the booked orders
    if policy.get("actualize_rule", "Off") == "Cutoff":
        cutoff = str(policy.get("actualize_cutoff") or "").strip()[:10] or str(today)[:10]
        orders = orders_by_snp_month(sc)
        groups = {}
        for r in rows:
            if r.get("UpdatedBy"):
                continue
            if _month_end(r["AllocMonth"]) < cutoff:
                groups.setdefault((r["SNP"], r["AllocMonth"]), []).append(r)
        for (snp, m), grp in groups.items():
            booked = orders.get((snp, m), 0.0)
            total = sum(_num(r["AllocatedQty"], 0.0) or 0.0 for r in grp)
            for r in grp:
                before = _num(r["AllocatedQty"], 0.0) or 0.0
                share = (before / total) if total > EPS else 1.0 / len(grp)
                after = round(booked * share, 6)
                r["AllocatedQty"] = after
                req_q, req_w = _num(r["RequestedQty"], 0.0) or 0.0, _num(r["RequestedWafers"])
                if req_w and req_q > EPS:
                    r["AllocatedWafers"] = round_wafers(after * req_w / req_q, rounding)
                _note(r, f"actualized {before:g} -> {after:g} (orders {booked:g}, cutoff {cutoff})")
                stats["actualized"] += 1
    return rows, stats


# ----------------------------------------------------------------- publish

def expand_publish_rows(rows_out, policy, sid):
    """Publish-time expansions of the ForecastDetail rows §56.2 built:
    DaySplitRule = Daily spreads each month row over its calendar days;
    RhjdCategory (non-blank) adds a copy of every row under that category.
    Returns (rows, stats)."""
    stats = {"day_rows": 0, "rhjd_rows": 0}
    rows = list(rows_out)
    if policy.get("day_split_rule", "Off") == "Daily":
        split = []
        for r in rows:
            month = str(r["Date"])[:7]
            y, m = int(month[:4]), int(month[5:7])
            ndays = calendar.monthrange(y, m)[1]
            qty = _num(r.get("Quantity"), 0.0) or 0.0
            waf = int(_num(r.get("UoMQuantity"), 0) or 0)
            per = round(qty / ndays, 6)
            acc_q = 0.0
            for d in range(1, ndays + 1):
                q = round(qty - acc_q, 6) if d == ndays else per
                acc_q += q
                w = (waf - (waf // ndays) * (ndays - 1)) if d == ndays else waf // ndays
                split.append({**r, "id": f"{r['id']}-D{d:02d}", "Date": f"{month}-{d:02d}",
                              "Quantity": q, "UoMQuantity": w})
        stats["day_rows"] = len(split)
        rows = split
    rhjd = str(policy.get("rhjd_category") or "").strip()
    if rhjd and rhjd != policy.get("publish_category"):
        copies = []
        for r in rows:
            copies.append({**r, "id": f"FD-{sid}-{rhjd}-" + r["id"].split(f"FD-{sid}-{r['Category']}-", 1)[-1],
                           "Category": rhjd})
        stats["rhjd_rows"] = len(copies)
        rows = rows + copies
    return rows, stats
