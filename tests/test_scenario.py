# -*- coding: utf-8 -*-
"""core/scenario.py -- scenario tree and delta overlay.

Contract: CONTRACTS.md section 2. These are the delta semantics the whole
"build beats buy" argument rests on, so they are tested hard: isolation
between siblings, fall-through reads, insert/delete visibility, commit /
discard, and -- the headline claim -- delta cost that tracks the number of
changed cells and NOT the size of the table.
"""

import pytest


PARTS = ("TM32-1", "TM32-2", "RAW-A", "RAW-B")


def mk_order(did, part, qty, due_date, site="F1", demand_type="Forecast",
             customer="C1", priority=1):
    """A spec-shaped IndependentDemand row for sc.insert().

    conftest's mk_demand speaks the compact vocabulary that build_store
    translates into spec rows; a row inserted straight into a live scenario has
    to arrive in the spec shape already.
    """
    return {"id": did, "Id": did, "Line": "1", "Site": site,
            "PartName": part, "Customer": customer,
            "OrderType": demand_type, "OrderPriority": priority,
            "DueDate": due_date, "RequestDate": due_date,
            "Quantity": float(qty), "Status": "Open"}


def mk_receipt(sid, part, qty, due_date, site="F1", supply_type="PO"):
    """The same, for ScheduledReceipt."""
    return {"id": sid, "Id": sid, "Line": "1", "Site": site,
            "Type": supply_type, "PartName": part, "Status": "Open",
            "Supplier": "INTERNAL", "StartDate": due_date,
            "DueDate": due_date, "Quantity": float(qty)}


def _net(H, n_parts=4, n_demands=3):
    parts = [H.mk_part(PARTS[i], "F1", lead_time=10 + i, onhand=100.0 + i)
             for i in range(n_parts)]
    demands = [H.mk_demand("D%d" % i, PARTS[i % n_parts], 50.0 + i,
                           "2026-11-%02d" % (1 + i))
               for i in range(n_demands)]
    return H.build_scn(parts=parts, demands=demands)


# --- isolation ----------------------------------------------------------------
def test_child_set_is_invisible_to_parent_and_siblings(H):
    store, base = _net(H)
    a = base.branch("A 案")
    b = base.branch("B 案")

    original = H.get_param(base, 0, "lead_time")
    assert original == 10

    H.set_param(a, 0, "lead_time", 99)

    assert H.get_param(a, 0, "lead_time") == 99
    assert H.get_param(base, 0, "lead_time") == original, "child leaked into parent"
    assert H.get_param(b, 0, "lead_time") == original, "child leaked into sibling"
    # lead time lives on PartSource now, so ask the helper where the cell is
    # and then read that same cell straight out of the base layer
    p_table, p_idx, p_col = H.param_cell(base, 0, "lead_time")
    assert store.table(p_table).get(p_idx, p_col) == original, \
        "scenario set() wrote into the base layer"

    H.set_param(b, 0, "lead_time", 1)
    assert H.get_param(a, 0, "lead_time") == 99
    assert H.get_param(b, 0, "lead_time") == 1
    assert H.get_param(base, 0, "lead_time") == original


def test_sibling_isolation_across_many_cells(H):
    store, base = _net(H)
    a = base.branch("A")
    b = base.branch("B")
    for idx in base.rows("Part"):
        H.set_param(a, idx, "onhand", 1.0)
        H.set_param(b, idx, "onhand", 2.0)
    for idx in base.rows("Part"):
        assert H.get_param(a, idx, "onhand") == 1.0
        assert H.get_param(b, idx, "onhand") == 2.0
        assert H.get_param(base, idx, "onhand") == 100.0 + idx


def test_branch_is_registered_as_child(H):
    store, base = _net(H)
    a = base.branch("A")
    assert a.parent is base
    assert a in base.children
    assert a.store is store
    assert a.sid != base.sid
    b = base.branch("B")
    assert b.sid != a.sid
    assert {c.sid for c in base.children} == {a.sid, b.sid}
    assert a.name == "A"


# --- fall-through reads -------------------------------------------------------
def test_reads_fall_through_three_levels(H):
    store, base = _net(H)
    s1 = base.branch("L1")
    s2 = s1.branch("L2")
    s3 = s2.branch("L3")

    # nothing set anywhere -> base value everywhere
    assert H.get_param(base, 1, "lead_time") == 11
    assert H.get_param(s3, 1, "lead_time") == 11

    H.set_param(s1, 1, "lead_time", 21)
    assert H.get_param(s1, 1, "lead_time") == 21
    assert H.get_param(s2, 1, "lead_time") == 21, "L2 did not fall through to L1"
    assert H.get_param(s3, 1, "lead_time") == 21, "L3 did not fall through to L1"
    assert H.get_param(base, 1, "lead_time") == 11

    H.set_param(s2, 1, "lead_time", 32)
    assert H.get_param(s3, 1, "lead_time") == 32, "L3 did not fall through to L2"
    assert H.get_param(s2, 1, "lead_time") == 32
    assert H.get_param(s1, 1, "lead_time") == 21
    assert H.get_param(base, 1, "lead_time") == 11

    H.set_param(s3, 1, "lead_time", 43)
    assert H.get_param(s3, 1, "lead_time") == 43
    assert H.get_param(s2, 1, "lead_time") == 32
    assert H.get_param(s1, 1, "lead_time") == 21
    assert H.get_param(base, 1, "lead_time") == 11

    # an untouched column on the same row still resolves to base
    assert H.get_param(s3, 1, "onhand") == 101.0


def test_nearest_ancestor_wins_per_cell(H):
    store, base = _net(H)
    s1 = base.branch("L1")
    s2 = s1.branch("L2")
    H.set_param(s1, 0, "lead_time", 7)
    H.set_param(s1, 0, "onhand", 7.0)
    H.set_param(s2, 0, "onhand", 8.0)
    assert H.get_param(s2, 0, "lead_time") == 7     # from L1
    assert H.get_param(s2, 0, "onhand") == 8.0      # own overlay wins


def test_row_dict_reflects_overlay(H):
    store, base = _net(H)
    s1 = base.branch("L1")
    # on-hand is a row in OnHand now, so that is the row whose dict overlays;
    # the Part row is checked too, because it must still fall through unchanged
    table, idx, col = H.set_param(s1, 2, "onhand", 0.0)
    assert table == "OnHand"
    rd_base = base.row_dict(table, idx)
    rd_s1 = s1.row_dict(table, idx)
    assert rd_base[col] == 102.0
    assert rd_s1[col] == 0.0
    assert rd_s1["PartName"] == "RAW-A"
    assert set(rd_s1) == set(store.table(table).colnames)

    rd_part = s1.row_dict("Part", 2)
    assert rd_part["id"] == "RAW-A@F1"
    assert rd_part["Name"] == "RAW-A"
    assert set(rd_part) == set(store.table("Part").colnames)


# --- insert -------------------------------------------------------------------
def test_insert_allocates_above_base_and_is_scenario_local(H):
    store, base = _net(H)
    n = store.table("IndependentDemand").n
    assert n == 3
    a = base.branch("A")
    b = base.branch("B")

    new_idx = a.insert("IndependentDemand", mk_order("NEW-1", "TM32-1", 500.0, "2026-12-15"))

    assert new_idx >= n, "inserted idx %r must sit above the base row count %r" % (new_idx, n)
    assert new_idx in a.rows("IndependentDemand")
    assert new_idx not in base.rows("IndependentDemand"), "insert leaked into parent"
    assert new_idx not in b.rows("IndependentDemand"), "insert leaked into sibling"
    assert list(base.rows("IndependentDemand")) == [0, 1, 2]
    assert store.table("IndependentDemand").n == n, "insert must not grow the base table"

    rd = a.row_dict("IndependentDemand", new_idx)
    assert rd["id"] == "NEW-1"
    assert rd["PartName"] == "TM32-1"
    assert rd["Quantity"] == 500.0
    assert rd["DueDate"] == "2026-12-15"
    assert a.get("IndependentDemand", new_idx, "Quantity") == 500.0


def test_insert_ids_are_distinct_and_ordered(H):
    store, base = _net(H)
    n = store.table("IndependentDemand").n
    a = base.branch("A")
    i1 = a.insert("IndependentDemand", mk_order("N1", "RAW-A", 1.0, "2026-11-20"))
    i2 = a.insert("IndependentDemand", mk_order("N2", "RAW-A", 2.0, "2026-11-21"))
    b = base.branch("B")
    i3 = b.insert("IndependentDemand", mk_order("N3", "RAW-B", 3.0, "2026-11-22"))
    assert len({i1, i2, i3}) == 3, "idx allocator handed out a duplicate"
    assert min(i1, i2, i3) >= n
    assert i1 < i2
    assert list(a.rows("IndependentDemand")) == [0, 1, 2, i1, i2]
    assert list(b.rows("IndependentDemand")) == [0, 1, 2, i3]


def test_inserted_row_is_visible_to_descendants(H):
    store, base = _net(H)
    a = base.branch("A")
    i1 = a.insert("IndependentDemand", mk_order("N1", "RAW-A", 9.0, "2026-11-20"))
    c = a.branch("A-child")
    assert i1 in c.rows("IndependentDemand")
    assert c.get("IndependentDemand", i1, "Quantity") == 9.0
    # the child can override the inserted row without touching the parent
    c.set("IndependentDemand", i1, "Quantity", 11.0)
    assert c.get("IndependentDemand", i1, "Quantity") == 11.0
    assert a.get("IndependentDemand", i1, "Quantity") == 9.0


def test_insert_into_a_second_table_is_independent(H):
    store, base = _net(H)
    a = base.branch("A")
    d = a.insert("IndependentDemand", mk_order("N1", "RAW-A", 1.0, "2026-11-20"))
    s = a.insert("ScheduledReceipt", mk_receipt("S9", "RAW-A", 7.0, "2026-11-01"))
    assert d in a.rows("IndependentDemand")
    assert s in a.rows("ScheduledReceipt")
    assert s not in a.rows("IndependentDemand")
    assert d not in a.rows("ScheduledReceipt")
    assert a.get("ScheduledReceipt", s, "Quantity") == 7.0


# --- delete -------------------------------------------------------------------
def test_delete_hides_row_in_that_scenario_only(H):
    store, base = _net(H)
    a = base.branch("A")
    b = base.branch("B")

    a.delete("IndependentDemand", 1)

    assert list(a.rows("IndependentDemand")) == [0, 2]
    assert list(base.rows("IndependentDemand")) == [0, 1, 2], "delete leaked into parent"
    assert list(b.rows("IndependentDemand")) == [0, 1, 2], "delete leaked into sibling"
    assert store.table("IndependentDemand").n == 3


def test_delete_propagates_down_but_not_up(H):
    store, base = _net(H)
    a = base.branch("A")
    a.delete("IndependentDemand", 0)
    c = a.branch("A-child")
    assert list(c.rows("IndependentDemand")) == [1, 2]
    c.delete("IndependentDemand", 2)
    assert list(c.rows("IndependentDemand")) == [1]
    assert list(a.rows("IndependentDemand")) == [1, 2], "child delete leaked into parent"


def test_delete_of_an_inserted_row(H):
    store, base = _net(H)
    a = base.branch("A")
    i1 = a.insert("IndependentDemand", mk_order("N1", "RAW-A", 1.0, "2026-11-20"))
    i2 = a.insert("IndependentDemand", mk_order("N2", "RAW-A", 2.0, "2026-11-21"))
    a.delete("IndependentDemand", i1)
    assert list(a.rows("IndependentDemand")) == [0, 1, 2, i2]


def test_rows_ordering_is_base_then_added(H):
    store, base = _net(H)
    a = base.branch("A")
    i1 = a.insert("IndependentDemand", mk_order("N1", "RAW-A", 1.0, "2026-11-20"))
    i2 = a.insert("IndependentDemand", mk_order("N2", "RAW-A", 2.0, "2026-11-21"))
    a.delete("IndependentDemand", 1)
    got = list(a.rows("IndependentDemand"))
    assert got == [0, 2, i1, i2], "rows() must be base asc then added asc"
    assert got == sorted(got)


# --- commit -------------------------------------------------------------------
def test_commit_moves_overlay_into_parent(H):
    store, base = _net(H)
    a = base.branch("A")
    H.set_param(a, 0, "lead_time", 55)
    H.set_param(a, 1, "onhand", 0.0)

    res = a.commit()

    assert isinstance(res, dict)
    assert set(res) == {"cells", "rows"}
    assert res["cells"] == 2
    assert H.get_param(base, 0, "lead_time") == 55
    assert H.get_param(base, 1, "onhand") == 0.0


def test_commit_is_visible_to_siblings_created_afterwards(H):
    store, base = _net(H)
    a = base.branch("A")
    H.set_param(a, 0, "lead_time", 55)

    before = base.branch("before-commit")
    H.set_param(before, 0, "lead_time", 3)   # pins its own value

    a.commit()

    after = base.branch("after-commit")
    assert H.get_param(after, 0, "lead_time") == 55, \
        "sibling created after commit must see the committed value"
    assert H.get_param(before, 0, "lead_time") == 3, \
        "commit must not stomp a sibling's own overlay"


def test_commit_moves_inserted_and_deleted_rows(H):
    store, base = _net(H)
    a = base.branch("A")
    i1 = a.insert("IndependentDemand", mk_order("N1", "RAW-A", 1.0, "2026-11-20"))
    a.delete("IndependentDemand", 0)

    res = a.commit()
    assert res["rows"] >= 1

    assert i1 in base.rows("IndependentDemand"), "committed insert did not reach the parent"
    assert 0 not in base.rows("IndependentDemand"), "committed delete did not reach the parent"
    assert base.get("IndependentDemand", i1, "id") == "N1"
    after = base.branch("after")
    assert list(after.rows("IndependentDemand")) == list(base.rows("IndependentDemand"))


def test_commit_into_a_middle_scenario_not_the_root(H):
    store, base = _net(H)
    s1 = base.branch("L1")
    s2 = s1.branch("L2")
    H.set_param(s2, 0, "lead_time", 77)
    s2.commit()
    assert H.get_param(s1, 0, "lead_time") == 77
    assert H.get_param(base, 0, "lead_time") == 10, \
        "commit must stop at the direct parent"


# --- discard ------------------------------------------------------------------
def test_discard_leaves_parent_untouched(H):
    store, base = _net(H)
    a = base.branch("A")
    H.set_param(a, 0, "lead_time", 55)
    H.set_param(a, 2, "onhand", 0.0)
    i1 = a.insert("IndependentDemand", mk_order("N1", "RAW-A", 1.0, "2026-11-20"))
    a.delete("IndependentDemand", 2)

    snapshot_cells = H.cells_snapshot(base, store)
    snapshot_rows = H.rows_snapshot(base, store)

    a.discard()

    assert a not in base.children
    assert all(c.sid != a.sid for c in base.children)
    assert H.cells_snapshot(base, store) == snapshot_cells
    assert H.rows_snapshot(base, store) == snapshot_rows
    assert H.get_param(base, 0, "lead_time") == 10
    assert H.get_param(base, 2, "onhand") == 102.0
    assert i1 not in base.rows("IndependentDemand")
    assert list(base.rows("IndependentDemand")) == [0, 1, 2]


def test_discard_one_sibling_keeps_the_other(H):
    store, base = _net(H)
    a = base.branch("A")
    b = base.branch("B")
    H.set_param(a, 0, "lead_time", 1)
    H.set_param(b, 0, "lead_time", 2)
    a.discard()
    assert b in base.children
    assert H.get_param(b, 0, "lead_time") == 2
    assert H.get_param(base, 0, "lead_time") == 10


# --- delta accounting ---------------------------------------------------------
def test_delta_cells_counts_changed_cells(H):
    store, base = _net(H)
    a = base.branch("A")
    assert a.delta_cells() == 0

    H.set_param(a, 0, "lead_time", 1)
    assert a.delta_cells() == 1
    H.set_param(a, 0, "lead_time", 2)
    assert a.delta_cells() == 1, "re-setting one cell must not grow the delta"
    H.set_param(a, 0, "onhand", 5.0)
    assert a.delta_cells() == 2
    H.set_param(a, 1, "lead_time", 9)
    assert a.delta_cells() == 3
    a.set("IndependentDemand", 0, "Quantity", 1.0)
    assert a.delta_cells() == 4, "(table, col) pairs must not collide across tables"


def test_delta_cells_does_not_count_the_parent_chain(H):
    store, base = _net(H)
    s1 = base.branch("L1")
    for idx in base.rows("Part"):
        H.set_param(s1, idx, "lead_time", 1)
    s2 = s1.branch("L2")
    assert s1.delta_cells() == 4
    assert s2.delta_cells() == 0, "a fresh child owns no cells"
    H.set_param(s2, 0, "onhand", 0.0)
    assert s2.delta_cells() == 1
    assert s1.delta_cells() == 4


def test_mem_bytes_is_positive_and_tracks_delta_size(H):
    store, base = _net(H)
    a = base.branch("A")
    H.set_param(a, 0, "lead_time", 1)
    one = a.mem_bytes()
    assert isinstance(one, int)
    assert one > 0
    for idx in base.rows("Part"):
        H.set_param(a, idx, "onhand", 0.0)
    many = a.mem_bytes()
    assert many >= one


def _wide_store(H, n_parts):
    parts = [H.mk_part("P%06d" % i, "F1", lead_time=10, onhand=100.0,
                       family="FAM-%d" % (i % 7))
             for i in range(n_parts)]
    return H.build_scn(parts=parts)


def test_delta_cost_is_independent_of_table_size(H):
    """The headline claim: a 10-cell delta costs the same on a huge table."""
    small_store, small_base = _wide_store(H, 20)
    big_store, big_base = _wide_store(H, 20000)

    small = small_base.branch("小表")
    big = big_base.branch("大表")
    for idx in range(10):
        H.set_param(small, idx, "lead_time", 42)
        H.set_param(big, idx, "lead_time", 42)

    assert small.delta_cells() == 10
    assert big.delta_cells() == 10, "delta_cells must count cells, not rows"

    s_mem, b_mem = small.mem_bytes(), big.mem_bytes()
    assert s_mem > 0 and b_mem > 0
    assert b_mem <= s_mem * 1.5 + 2048, (
        "delta mem grew with table size: 20 rows -> %d B, 20000 rows -> %d B"
        % (s_mem, b_mem))

    base_table_mem = big_store.table("Part").mem_bytes()
    assert base_table_mem > 50 * b_mem, (
        "a 10-cell delta (%d B) should be orders of magnitude under the base "
        "table (%d B)" % (b_mem, base_table_mem))


def test_many_scenarios_on_one_big_table_stay_cheap(H):
    big_store, big_base = _wide_store(H, 20000)
    scens = []
    for k in range(50):
        sc = big_base.branch("案 %d" % k)
        H.set_param(sc, k, "onhand", float(k))
        H.set_param(sc, k, "lead_time", k)
        scens.append(sc)
    assert all(sc.delta_cells() == 2 for sc in scens)
    total = sum(sc.mem_bytes() for sc in scens)
    assert total < big_store.table("Part").mem_bytes(), (
        "50 two-cell scenarios (%d B) must not cost more than one copy of the "
        "base table (%d B)" % (total, big_store.table("Part").mem_bytes()))
    # and they are still mutually isolated
    for k, sc in enumerate(scens):
        assert H.get_param(sc, k, "onhand") == float(k)
        assert H.get_param(big_base, k, "onhand") == 100.0


# --- touched_nodes ------------------------------------------------------------
def test_touched_nodes_from_part_change(H):
    store, base = _net(H)
    a = base.branch("A")
    assert a.touched_nodes() == set()
    H.set_param(a, 0, "lead_time", 1)
    assert "TM32-1@F1" in a.touched_nodes()
    H.set_param(a, 2, "onhand", 0.0)
    assert {"TM32-1@F1", "RAW-A@F1"} <= a.touched_nodes()


def test_touched_nodes_from_demand_change(H):
    store, base = _net(H)
    a = base.branch("A")
    node = H.node_of_demand_row(a, 1)
    a.set("IndependentDemand", 1, "Quantity", 1234.0)
    assert node in a.touched_nodes()


def test_touched_nodes_from_inserted_demand(H):
    store, base = _net(H)
    a = base.branch("A")
    a.insert("IndependentDemand", mk_order("N1", "RAW-B", 1.0, "2026-11-20"))
    assert "RAW-B@F1" in a.touched_nodes()
