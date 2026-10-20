from dbsim import balance, db, scenario, storage
from dbsim.schema import BASE_SID


def _leaf_snp(c):
    """An SNP part name with a CASDP mapping and some demand."""
    r = db.one(c, "SELECT m.SNP, m.CASDP FROM SNPtoJDPtoCASDP m JOIN IndependentDemand d ON d.PartName = m.SNP "
                  "WHERE m.CASDP IS NOT NULL LIMIT 1")
    return r["SNP"], r["CASDP"]


def test_loaded_counts(conn):
    rows = db.query(conn, "SELECT COUNT(*) AS n FROM Part")
    assert rows[0]["n"] > 100
    assert scenario.get_scenario(conn, BASE_SID) is not None


def test_branch_delta_is_one_row_one_cell(conn):
    snp, _ = _leaf_snp(conn)
    s = scenario.create_scenario(conn, "what-if", BASE_SID, "tester")
    chain = scenario.chain_of(conn, s["sid"])
    assert chain == [BASE_SID, s["sid"]]
    dem = db.one(conn, "SELECT id, Quantity FROM IndependentDemand WHERE PartName=%s LIMIT 1", (snp,))
    scenario.set_cell(conn, s["sid"], chain, "IndependentDemand", dem["id"], "Quantity", dem["Quantity"] + 1000)
    d = scenario.delta_summary(conn, s["sid"])
    assert d["rows"] == 1 and d["cells"] == 1 and d["tables"][0]["table"] == "IndependentDemand"
    # the branch sees the new value, the base keeps the old one
    assert scenario.get_row(conn, "IndependentDemand", chain, dem["id"])["Quantity"] == dem["Quantity"] + 1000
    assert scenario.get_row(conn, "IndependentDemand", [BASE_SID], dem["id"])["Quantity"] == dem["Quantity"]
    # row counts agree (an upsert replaces, never adds)
    assert scenario.count(conn, "IndependentDemand", chain) == scenario.count(conn, "IndependentDemand", [BASE_SID])
    # setting the cell back removes the delta row
    scenario.set_cell(conn, s["sid"], chain, "IndependentDemand", dem["id"], "Quantity", dem["Quantity"])
    assert scenario.delta_summary(conn, s["sid"])["rows"] == 0
    scenario.delete_scenario(conn, s["sid"])
    assert scenario.get_scenario(conn, s["sid"]) is None


def test_balance_changes_only_touched_node(conn):
    snp, casdp = _leaf_snp(conn)
    s = scenario.create_scenario(conn, "demand up", BASE_SID)
    chain = scenario.chain_of(conn, s["sid"])
    dem = db.one(conn, "SELECT id, Quantity, DueDate FROM IndependentDemand WHERE PartName=%s LIMIT 1", (snp,))
    month = dem["DueDate"].isoformat()[:7]
    before = balance.compute(conn, [BASE_SID], "CASDP", start=month, months=3)
    scenario.set_cell(conn, s["sid"], chain, "IndependentDemand", dem["id"], "Quantity", dem["Quantity"] + 1000)
    after = balance.compute(conn, chain, "CASDP", start=month, months=3)
    b = {r["node"]: r for r in before["rows"]}
    a = {r["node"]: r for r in after["rows"]}
    assert set(a) == set(b)
    for node in b:
        if node == casdp:
            assert a[node]["cells"][month]["demand"] == b[node]["cells"][month]["demand"] + 1000
            assert a[node]["cells"][month]["balance"] == b[node]["cells"][month]["balance"] - 1000
        else:
            assert a[node]["cells"] == b[node]["cells"]
    # the base is untouched
    again = balance.compute(conn, [BASE_SID], "CASDP", start=month, months=3)
    assert again["rows"] == before["rows"]
    scenario.delete_scenario(conn, s["sid"])


def test_chain_depth_two_nearest_wins(conn):
    snp, _ = _leaf_snp(conn)
    s1 = scenario.create_scenario(conn, "l1", BASE_SID)
    s2 = scenario.create_scenario(conn, "l2", s1["sid"])
    c1 = scenario.chain_of(conn, s1["sid"])
    c2 = scenario.chain_of(conn, s2["sid"])
    assert c2 == [BASE_SID, s1["sid"], s2["sid"]]
    dem = db.one(conn, "SELECT id, Quantity FROM IndependentDemand WHERE PartName=%s LIMIT 1", (snp,))
    scenario.set_cell(conn, s1["sid"], c1, "IndependentDemand", dem["id"], "Quantity", 1.0)
    assert scenario.get_row(conn, "IndependentDemand", c2, dem["id"])["Quantity"] == 1.0   # inherited
    scenario.set_cell(conn, s2["sid"], c2, "IndependentDemand", dem["id"], "Quantity", 2.0)
    assert scenario.get_row(conn, "IndependentDemand", c2, dem["id"])["Quantity"] == 2.0   # nearest wins
    assert scenario.get_row(conn, "IndependentDemand", c1, dem["id"])["Quantity"] == 1.0
    # delete in the leaf hides the row there only
    scenario.delete_row(conn, s2["sid"], c2, "IndependentDemand", dem["id"])
    assert scenario.get_row(conn, "IndependentDemand", c2, dem["id"]) is None
    assert scenario.get_row(conn, "IndependentDemand", c1, dem["id"]) is not None
    assert scenario.count(conn, "IndependentDemand", c2) == scenario.count(conn, "IndependentDemand", c1) - 1
    # an inserted row shows up in the branch and not in the parent
    scenario.insert_row(conn, s2["sid"], c2, "IndependentDemand",
                        {"id": "NEW-1", "PartName": snp, "Site": "F1", "DueDate": "2026-11-01", "Quantity": 5})
    assert scenario.get_row(conn, "IndependentDemand", c2, "NEW-1")["Quantity"] == 5.0
    assert scenario.get_row(conn, "IndependentDemand", c1, "NEW-1") is None
    scenario.delete_scenario(conn, s1["sid"])        # cascades to s2
    assert scenario.get_scenario(conn, s2["sid"]) is None
    assert db.one(conn, "SELECT COUNT(*) AS n FROM IndependentDemand_delta")["n"] == 0


def test_storage_report(conn):
    s = scenario.create_scenario(conn, "st", BASE_SID)
    chain = scenario.chain_of(conn, s["sid"])
    oh = db.one(conn, "SELECT id FROM OnHand LIMIT 1")
    scenario.set_cell(conn, s["sid"], chain, "OnHand", oh["id"], "Quantity", 1)
    rep = storage.report(conn)
    assert rep["base"]["rows"] > 0 and rep["base"]["bytes"] > 0
    assert rep["scenarios"][0]["is_base"]
    me = next(r for r in rep["scenarios"] if r["sid"] == s["sid"])
    assert me["delta_rows"] == 1 and me["delta_cells"] == 1 and me["pct_of_base"] < 1
    # one branch: a full copy would double the base; the delta tables (even
    # with their fixed 16 KB pages) stay well below that
    assert rep["totals"]["branches"] == 1
    assert rep["totals"]["full_copy_bytes"] >= rep["totals"]["actual_bytes"]
    assert rep["process"]["rss_bytes"] is None or rep["process"]["rss_bytes"] > 0
    scenario.delete_scenario(conn, s["sid"])


def test_api_roundtrip(client):
    h = client.get("/api/health").json()
    assert h["ok"] and h["loaded"] and h["counts"]["Part"] > 0
    r = client.post("/api/scenarios", json={"name": "api what-if"}).json()
    sid = r["sid"]
    rows = client.get(f"/api/scenario/{sid}/table/OnHand", params={"limit": 1}).json()
    oid = rows["rows"][0]["id"]
    e = client.post(f"/api/scenario/{sid}/edit", json={"table": "OnHand", "id": oid, "col": "Quantity", "val": 7}).json()
    assert e["delta"] and e["cols"] == ["Quantity"] and e["delta_summary"]["rows"] == 1
    d = client.get(f"/api/scenario/{sid}/delta").json()
    assert d["rows"] == 1 and d["rows_detail"][0]["table"] == "OnHand" and d["rows_detail"][0]["Quantity"] == 7
    bal = client.get(f"/api/scenario/{sid}/balance", params={"level": "SNP", "months": 3}).json()
    assert bal["level"] == "SNP" and bal["rows"] and bal["months"] and "ms_sql" in bal
    ex = client.get(f"/api/scenario/{sid}/balance", params={"explain": "true"}).json()
    assert "WITH" in ex["sql"] and sid in ex["sql"]
    st = client.get("/api/storage").json()
    assert any(s["sid"] == sid and s["delta_rows"] == 1 for s in st["scenarios"])
    assert client.get(f"/api/scenario/{sid}/balance", params={"level": "X"}).status_code == 400
    assert client.get("/api/scenario/nope/balance").status_code == 404
    assert client.delete(f"/api/scenarios/{sid}").json()["ok"]
    assert client.delete("/api/scenarios/s0").status_code == 400


def test_demand_on_the_casdp_part_counts_at_its_row(conn):
    """No BOM explosion here: an order booked on the CASDP part itself must
    show up in the CASDP row (and not in any SNP row)."""
    dem = db.one(conn, "SELECT d.id, d.PartName, d.Quantity, d.DueDate FROM IndependentDemand d "
                       "JOIN SNPtoJDPtoCASDP m ON m.CASDP = d.PartName LIMIT 1")
    month = dem["DueDate"].isoformat()[:7]
    s = scenario.create_scenario(conn, "casdp demand", BASE_SID)
    chain = scenario.chain_of(conn, s["sid"])
    before = balance.compute(conn, [BASE_SID], "CASDP", start=month, months=1)
    scenario.set_cell(conn, s["sid"], chain, "IndependentDemand", dem["id"], "Quantity", dem["Quantity"] + 500)
    after = balance.compute(conn, chain, "CASDP", start=month, months=1)
    b = {r["node"]: r["cells"][month]["demand"] for r in before["rows"]}
    a = {r["node"]: r["cells"][month]["demand"] for r in after["rows"]}
    assert a[dem["PartName"]] == b[dem["PartName"]] + 500
    snp = balance.compute(conn, chain, "SNP", start=month, months=1)
    assert all(r["node"] != dem["PartName"] for r in snp["rows"])
    scenario.delete_scenario(conn, s["sid"])
