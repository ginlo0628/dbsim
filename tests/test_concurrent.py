# -*- coding: utf-8 -*-
"""併行規劃：多人在同一份 base 上各自規劃。

Contract: CONTRACTS.md 追加契約 v2 第 10–11 節。兩個主張要被證明：
(1) 隔離 —— 一位規劃員看不到、也蓋不掉另一位的改動；
(2) parent-wins —— 母情境一變，沒有自己蓋過那一格的人立刻跟著變。
"""

import pytest

from engine.incremental import IncrementalPlanner
from engine.mrp import TODAY, plan


def net(H):
    """FG -> SUB -> RAW，三層就夠展示傳播與隔離。"""
    return H.build_scn(
        parts=[
            H.mk_part("FG", "F1", type="Make", lead_time=7, yld=0.8, onhand=0.0),
            H.mk_part("SUB", "F1", type="Make", lead_time=5, yld=0.9, onhand=0.0),
            H.mk_part("RAW", "F1", type="Buy", lead_time=14, onhand=50.0),
        ],
        boms=[
            H.mk_bom("B1", "FG", "SUB", qty_per=2.0),
            H.mk_bom("B2", "SUB", "RAW", qty_per=3.0),
        ],
        demands=[H.mk_demand("D1", "FG", 100.0, "2026-12-01")],
    )


def _fg(store):
    return store.table("Part").idx_of("FG@F1")


# ---------------------------------------------------------------- 隔離

def test_siblings_cannot_see_each_others_edits(H):
    store, base = net(H)
    a = base.branch("A 的規劃", owner="阿凱")
    b = base.branch("B 的規劃", owner="小雯")
    i = _fg(store)
    before = H.get_param(base, i, "lead_time")

    H.set_param(a, i, "lead_time", 40)

    assert H.get_param(a, i, "lead_time") == 40
    assert H.get_param(b, i, "lead_time") == before, "B 不該看到 A 的改動"
    assert H.get_param(base, i, "lead_time") == before, "base 不該被子情境動到"


def test_same_cell_different_values_per_planner(H):
    """兩個人改同一格，各自讀到自己的值——這是併行規劃的最強主張。"""
    store, base = net(H)
    a = base.branch("A", owner="阿凱")
    b = base.branch("B", owner="小雯")
    c = base.branch("C", owner="Ken")
    i = _fg(store)

    H.set_param(a, i, "lead_time", 40)
    H.set_param(b, i, "lead_time", 90)

    assert H.get_param(a, i, "lead_time") == 40
    assert H.get_param(b, i, "lead_time") == 90
    assert H.get_param(c, i, "lead_time") == H.get_param(base, i, "lead_time")


def test_each_planner_plan_equals_its_own_cold_plan(H):
    """併行下的正確性：每個人的增量結果都要等於單獨跑全量的結果。"""
    store, base = net(H)
    crew = []
    for owner, lead in (("阿凱", 40), ("小雯", 90), ("Ken", 3)):
        sc = base.branch(owner, owner=owner)
        ip = IncrementalPlanner(sc, today=TODAY)
        ip.full()
        crew.append((sc, ip, lead))

    i = _fg(store)
    # 交錯改動，模擬多人同時在動
    for sc, ip, lead in crew:
        H.apply_param(ip, i, "lead_time", lead)
    for sc, ip, lead in crew:
        ip.apply_change("Part", i, "SafetyStock", float(lead))

    for sc, ip, _ in crew:
        H.assert_plans_equal(ip.result(), plan(sc, today=TODAY),
                             label=f"{sc.owner} 併行", names=("incr", "cold"))

    # 三個人的計畫彼此不同（否則這個測試證明不了任何事）。
    # 用下料日與遲交天數當簽章——張數可能碰巧相同，日期不會。
    def sig(res):
        return tuple(sorted((p["release_date"], p["late_days"], round(p["qty"], 3))
                            for nr in res.nodes.values() for p in nr.planned))

    sigs = {sc.owner: sig(ip.result()) for sc, ip, _ in crew}
    assert len(set(sigs.values())) == len(crew), f"三人計畫竟然完全一樣: {sigs}"


def test_delta_cost_is_per_planner_not_per_dataset(H):
    store, base = net(H)
    i = _fg(store)
    sizes = []
    for n in range(5):
        sc = base.branch(f"p{n}", owner=f"planner{n}")
        H.set_param(sc, i, "lead_time", 10 + n)
        sizes.append(sc.mem_bytes())
    assert max(sizes) - min(sizes) < 200, "同樣改一格，成本不該隨人數改變"
    assert sum(sizes) < store.mem_bytes(), "五個人的差異加起來仍遠小於 base"


# --------------------------------------------------------- parent-wins

def test_commit_propagates_to_siblings_that_did_not_override(H):
    store, base = net(H)
    a = base.branch("A", owner="阿凱")
    b = base.branch("B", owner="小雯")
    i = _fg(store)

    H.set_param(a, i, "lead_time", 40)
    a.commit()

    assert H.get_param(base, i, "lead_time") == 40
    assert H.get_param(b, i, "lead_time") == 40, "B 沒蓋過這格，就該看到母情境的新值"


def test_child_own_value_beats_the_parent_change(H):
    """子情境自己蓋過的那一格，不會被母情境的新值覆蓋。"""
    store, base = net(H)
    a = base.branch("A", owner="阿凱")
    b = base.branch("B", owner="小雯")
    i = _fg(store)

    H.set_param(b, i, "lead_time", 90)      # B 先有自己的主張
    H.set_param(a, i, "lead_time", 40)
    a.commit()

    assert H.get_param(base, i, "lead_time") == 40
    assert H.get_param(b, i, "lead_time") == 90, "B 自己的值該贏"
    # 但 B 沒碰過的其他欄位仍讀得到母情境
    H.set_param(base, i, "onhand", 777.0)
    assert H.get_param(b, i, "onhand") == 777.0


def test_propagated_replan_matches_cold_plan(H):
    """母情境變動後，子情境重算的結果仍要等於它自己的全量計畫。"""
    store, base = net(H)
    b = base.branch("B", owner="小雯")
    ip = IncrementalPlanner(b, today=TODAY)
    ip.full()

    a = base.branch("A", owner="阿凱")
    i = _fg(store)
    H.set_param(a, i, "lead_time", 40)
    touched = a.touched_nodes()
    a.commit()

    ip.invalidate(touched)
    ip.recompute()
    H.assert_plans_equal(ip.result(), plan(b, today=TODAY),
                         label="傳播後", names=("incr", "cold"))


# ------------------------------------------------------------- 樹結構

def test_descendants_walks_the_whole_subtree(H):
    store, base = net(H)
    a = base.branch("A", owner="阿凱")
    b = base.branch("B", owner="小雯")
    a1 = a.branch("A1", owner="阿凱")
    a2 = a.branch("A2", owner="阿凱")
    a1x = a1.branch("A1X", owner="阿凱")

    got = {s.sid for s in base.descendants()}
    assert got == {a.sid, b.sid, a1.sid, a2.sid, a1x.sid}
    assert {s.sid for s in a.descendants()} == {a1.sid, a2.sid, a1x.sid}
    assert b.descendants() == []


def test_owner_is_carried_and_reported(H):
    store, base = net(H)
    sc = base.branch("我的規劃", owner="阿凱")
    assert sc.owner == "阿凱"
    info = sc.info()
    assert info["owner"] == "阿凱"
    assert info["parent"] == base.sid
    assert base.info()["owner"] == ""


def test_discard_leaves_no_trace_on_the_parent(H):
    store, base = net(H)
    i = _fg(store)
    snapshot = H.get_param(base, i, "lead_time")
    sc = base.branch("丟掉的", owner="路人")
    H.set_param(sc, i, "lead_time", 999)
    sc.discard()

    assert H.get_param(base, i, "lead_time") == snapshot
    assert sc.sid not in {c.sid for c in base.children}
    assert base.descendants() == []
