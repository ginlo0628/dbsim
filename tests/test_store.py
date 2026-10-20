# -*- coding: utf-8 -*-
"""core/store.py -- columnar in-memory store.

Contract: CONTRACTS.md section 1.
"""

import pytest

from core.store import Store


COLS = ["id", "part", "site", "qty", "note"]


def _t():
    store = Store()
    return store, store.add_table("T", list(COLS))


# --- construction -------------------------------------------------------------
def test_add_table_shape():
    store, t = _t()
    assert t.name == "T"
    assert t.colnames == COLS
    assert set(t.cols) == set(COLS)
    assert all(t.cols[c] == [] for c in COLS)
    assert t.n == 0
    assert list(t.rows()) == []
    assert t.rows() == range(0)
    assert t.id_index == {}


def test_table_lookup_is_identity():
    store, t = _t()
    assert store.table("T") is t
    assert store.tables["T"] is t


def test_table_names():
    store = Store()
    store.add_table("A", ["id", "x"])
    store.add_table("B", ["id", "y"])
    store.add_table("C", ["id", "z"])
    names = store.table_names()
    assert isinstance(names, list)
    assert set(names) == {"A", "B", "C"}
    assert len(names) == 3


def test_schema_tables_all_creatable(H):
    store = H.new_store()
    schema = H.get_schema()
    assert set(store.table_names()) == set(schema)
    for name, cols in schema.items():
        assert store.table(name).colnames == list(cols)
        assert store.table(name).n == 0


# --- append / get / set -------------------------------------------------------
def test_append_returns_sequential_index_and_bumps_n():
    store, t = _t()
    for i in range(5):
        assert t.n == i
        idx = t.append({"id": "K%d" % i, "part": "P%d" % i, "site": "F1",
                        "qty": float(i), "note": None})
        assert idx == i
        assert t.n == i + 1
    assert list(t.rows()) == [0, 1, 2, 3, 4]


def test_append_fills_missing_columns_with_none():
    store, t = _t()
    idx = t.append({"id": "K0", "qty": 3.5})
    assert t.get(idx, "id") == "K0"
    assert t.get(idx, "qty") == 3.5
    assert t.get(idx, "part") is None
    assert t.get(idx, "site") is None
    assert t.get(idx, "note") is None
    # every column list stays the same length as n
    assert all(len(t.cols[c]) == t.n for c in COLS)


def test_get_reads_back_every_value_type():
    store, t = _t()
    t.append({"id": "K0", "part": "P", "site": "F1", "qty": 0.0, "note": None})
    t.append({"id": "K1", "part": "Q", "site": "F2", "qty": 12, "note": "x"})
    assert t.get(0, "qty") == 0.0
    assert t.get(1, "qty") == 12
    assert t.get(1, "note") == "x"
    assert t.get(0, "note") is None


def test_set_roundtrip_and_backing_list():
    store, t = _t()
    t.append({"id": "K0", "part": "P", "site": "F1", "qty": 1.0})
    t.set(0, "qty", 99.5)
    assert t.get(0, "qty") == 99.5
    assert t.cols["qty"][0] == 99.5
    t.set(0, "note", "hello")
    assert t.get(0, "note") == "hello"


def test_set_touches_exactly_one_cell():
    store, t = _t()
    for i in range(4):
        t.append({"id": "K%d" % i, "part": "P%d" % i, "site": "F1",
                  "qty": float(i), "note": "n%d" % i})
    before = {(i, c): t.get(i, c) for i in t.rows() for c in COLS}

    t.set(2, "qty", -7.0)

    for i in t.rows():
        for c in COLS:
            if (i, c) == (2, "qty"):
                assert t.get(i, c) == -7.0
            else:
                assert t.get(i, c) == before[(i, c)], \
                    "set() leaked into row %d col %s" % (i, c)


# --- column independence ------------------------------------------------------
def test_columns_are_distinct_lists_not_aliases():
    store = Store()
    t = store.add_table("T", ["id", "a", "b", "c"])
    for c in ("a", "b", "c"):
        for d in ("a", "b", "c"):
            if c != d:
                assert t.cols[c] is not t.cols[d], \
                    "columns %s and %s share one list" % (c, d)

    t.append({"id": "K0", "a": 1, "b": 1, "c": 1})
    t.set(0, "a", 42)
    assert t.get(0, "a") == 42
    assert t.get(0, "b") == 1
    assert t.get(0, "c") == 1


def test_missing_columns_do_not_alias_across_rows():
    store = Store()
    t = store.add_table("T", ["id", "a", "b"])
    t.append({"id": "K0"})
    t.append({"id": "K1"})
    t.set(0, "a", "only-row-0")
    assert t.get(0, "a") == "only-row-0"
    assert t.get(1, "a") is None
    assert t.get(0, "b") is None


def test_two_tables_are_independent():
    store = Store()
    a = store.add_table("A", ["id", "v"])
    b = store.add_table("B", ["id", "v"])
    a.append({"id": "K0", "v": 1})
    assert a.n == 1
    assert b.n == 0
    b.append({"id": "K0", "v": 2})
    a.set(0, "v", 111)
    assert a.get(0, "v") == 111
    assert b.get(0, "v") == 2
    assert a.cols["v"] is not b.cols["v"]


# --- id_index -----------------------------------------------------------------
def test_id_index_maintained_by_append():
    store, t = _t()
    keys = ["RAW-A@F1", "RAW-B@F1", "TM32-1@F2"]
    for i, k in enumerate(keys):
        assert t.append({"id": k, "qty": float(i)}) == i
    assert t.id_index == {k: i for i, k in enumerate(keys)}
    for i, k in enumerate(keys):
        assert t.idx_of(k) == i
        assert t.key_of(i) == k


def test_idx_of_unknown_key_is_none():
    store, t = _t()
    t.append({"id": "K0"})
    assert t.idx_of("nope") is None
    assert t.idx_of("") is None
    assert t.idx_of("K0") == 0


def test_id_index_scales_to_many_rows():
    store, t = _t()
    n = 2000
    for i in range(n):
        t.append({"id": "P%05d@F1" % i, "part": "P%05d" % i, "site": "F1",
                  "qty": float(i)})
    assert t.n == n
    assert len(t.id_index) == n
    assert t.idx_of("P00000@F1") == 0
    assert t.idx_of("P01999@F1") == n - 1
    assert t.key_of(1234) == "P01234@F1"
    assert t.get(t.idx_of("P00777@F1"), "qty") == 777.0


def test_key_of_matches_id_column(H):
    store = H.build_store(parts=[
        H.mk_part("RAW-A", "F1"),
        H.mk_part("RAW-A", "F2"),
        H.mk_part("TM32-1", "F1", type="Make"),
    ])
    t = store.table("Part")
    for idx in t.rows():
        assert t.key_of(idx) == t.get(idx, "id")
        assert t.idx_of(t.key_of(idx)) == idx
    assert t.idx_of("RAW-A@F2") == 1


# --- rows() -------------------------------------------------------------------
def test_rows_is_a_range_over_committed_rows():
    store, t = _t()
    for i in range(7):
        t.append({"id": "K%d" % i})
    assert t.rows() == range(7)
    assert list(t.rows()) == list(range(7))
    assert len(t.rows()) == t.n


# --- mem_bytes ----------------------------------------------------------------
def test_mem_bytes_monotonic_per_append():
    store, t = _t()
    prev = t.mem_bytes()
    assert isinstance(prev, int)
    assert prev >= 0
    for i in range(50):
        t.append({"id": "K%d" % i, "part": "P%d" % i, "site": "F1",
                  "qty": float(i), "note": "note-%d" % i})
        cur = t.mem_bytes()
        assert isinstance(cur, int)
        assert cur >= prev, "mem_bytes shrank after append #%d" % i
        prev = cur


def test_mem_bytes_grows_with_volume():
    store, t = _t()
    for i in range(100):
        t.append({"id": "K%d" % i, "part": "P%d" % i, "site": "F1",
                  "qty": float(i), "note": "n"})
    small = t.mem_bytes()
    for i in range(100, 5100):
        t.append({"id": "K%d" % i, "part": "P%d" % i, "site": "F1",
                  "qty": float(i), "note": "n"})
    big = t.mem_bytes()
    assert big > small
    assert big > 5000, "5100 rows x 5 cols should not estimate under 5KB"


def test_store_tables_each_report_mem(H):
    store = H.new_store()
    for i in range(200):
        store.table("Part").append(H.mk_part("P%03d" % i, "F1"))
    assert store.table("Part").mem_bytes() > 0
    assert store.table("Calendar").mem_bytes() >= 0
    total = sum(store.table(n).mem_bytes() for n in store.table_names())
    assert total >= store.table("Part").mem_bytes()
