"""Route A (CONTRACTS §72.3): the planner's results land in MariaDB, with
history.

The engine still plans in RAM. After every recompute the nodes it touched are
written as one *run*; a full plan writes every node. Nothing is overwritten,
so the tables are a history: the state of a scenario at any run is "for each
node, the newest run at or before it that wrote the node", resolved along the
scenario chain the same way the planner itself inherits results from its
parent (a branch starts from the parent's results as they were when the branch
was made, which the ``branch`` marker run pins).

  plan_run    one row per recompute: load_id, sid, parent_sid, ts, mode
              (full | incremental | resettle | branch | restore), what
              triggered it, how many nodes, the summary KPIs, status
  plan_node   per (run, node): late days, counts, planned qty, exceptions
  plan_order  per (run, node, seq): a planned receipt (NodeResult.planned)
  plan_event  per (run, node, seq): a supply / demand event (NodeResult.events)

A full plan of a large network (sample0723: 15,790 nodes, hundreds of
thousands of events) is written by a background thread so /api/load does not
wait for it; ``plan_run.status`` says ``writing`` until it is done.
"""
from __future__ import annotations

import json
import threading
from datetime import datetime, timezone

import dbconn
from dbconn import db

CHUNK = 2000
ASYNC_ABOVE = 3000          # nodes; a bigger full write goes to a thread
_ORDER_COLS = ("receipt_date", "release_date", "need_date", "qty", "late_days", "exception")
_EVENT_COLS = ("date", "kind", "qty", "ref")

_DDL = [
    """CREATE TABLE IF NOT EXISTS plan_run (
  id             INT AUTO_INCREMENT PRIMARY KEY,
  load_id        INT NOT NULL,
  sid            VARCHAR(32) NOT NULL,
  parent_sid     VARCHAR(32) NULL,
  ts             VARCHAR(40) NOT NULL,
  mode           VARCHAR(16) NOT NULL,
  `trigger`      VARCHAR(255) NULL,
  event_id       INT NULL,
  recomputed     INT NOT NULL DEFAULT 0,
  total_nodes    INT NOT NULL DEFAULT 0,
  ms             DOUBLE NOT NULL DEFAULT 0,
  planned        INT NOT NULL DEFAULT 0,
  late           INT NOT NULL DEFAULT 0,
  max_late_days  INT NOT NULL DEFAULT 0,
  shortage_nodes INT NOT NULL DEFAULT 0,
  status         VARCHAR(8) NOT NULL DEFAULT 'done',
  KEY ix_run_scope (load_id, sid, id)
) ENGINE=InnoDB""",
    """CREATE TABLE IF NOT EXISTS plan_node (
  run_id      INT NOT NULL,
  node        VARCHAR(191) NOT NULL,
  part        VARCHAR(191) NULL,
  site        VARCHAR(64) NULL,
  late_days   INT NOT NULL DEFAULT 0,
  n_events    INT NOT NULL DEFAULT 0,
  n_planned   INT NOT NULL DEFAULT 0,
  planned_qty DOUBLE NOT NULL DEFAULT 0,
  scrap       DOUBLE NOT NULL DEFAULT 0,
  unmet       DOUBLE NOT NULL DEFAULT 0,
  fence       VARCHAR(16) NULL,
  exceptions  VARCHAR(512) NULL,
  PRIMARY KEY (run_id, node),
  KEY ix_node_run (node, run_id)
) ENGINE=InnoDB""",
    """CREATE TABLE IF NOT EXISTS plan_order (
  run_id       INT NOT NULL,
  node         VARCHAR(191) NOT NULL,
  seq          INT NOT NULL,
  receipt_date VARCHAR(16) NULL,
  release_date VARCHAR(16) NULL,
  need_date    VARCHAR(16) NULL,
  qty          DOUBLE NULL,
  late_days    INT NULL,
  exception    VARCHAR(64) NULL,
  extra        LONGTEXT NULL,
  PRIMARY KEY (run_id, node, seq)
) ENGINE=InnoDB""",
    """CREATE TABLE IF NOT EXISTS plan_event (
  run_id INT NOT NULL,
  node   VARCHAR(191) NOT NULL,
  seq    INT NOT NULL,
  `date` VARCHAR(16) NULL,
  kind   VARCHAR(32) NULL,
  qty    DOUBLE NULL,
  ref    VARCHAR(191) NULL,
  extra  LONGTEXT NULL,
  PRIMARY KEY (run_id, node, seq)
) ENGINE=InnoDB""",
]
_ready = set()
_LOCK = threading.Lock()
_THREADS = []


def _ensure(c):
    if dbconn.DATABASE not in _ready:
        for stmt in _DDL:
            dbconn.execute(c, stmt)
        _ready.add(dbconn.DATABASE)


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _js(v):
    return json.dumps(v, ensure_ascii=False, default=str)


def _num(v):
    try:
        return float(v) if v is not None else None
    except (TypeError, ValueError):
        return None


def _s(v, n=191):
    return None if v is None else str(v)[:n]


# ----------------------------------------------------------------- writing

def _node_rows(run_id, nodes, res, sc, ix):
    """(plan_node rows, plan_order rows, plan_event rows) for ``nodes``."""
    nrows, orows, erows = [], [], []
    for node in nodes:
        nr = res.nodes.get(node)
        if nr is None:
            continue
        pidx = ix.part.get(node) if ix is not None else None
        part = sc.get("Part", pidx, "Name") if pidx is not None else None
        site = sc.get("Part", pidx, "Site") if pidx is not None else None
        late = max((int(p.get("late_days") or 0) for p in nr.planned), default=0)
        pqty = sum(float(p.get("qty") or 0) for p in nr.planned)
        nrows.append((run_id, node, _s(part), _s(site, 64), late, len(nr.events), len(nr.planned), pqty,
                      float(getattr(nr, "scrap", 0.0) or 0.0), float(getattr(nr, "unmet", 0.0) or 0.0),
                      _s(getattr(nr, "fence", None), 16), _s(_js(nr.exceptions()), 512)))
        for i, p in enumerate(nr.planned):
            extra = {k: v for k, v in p.items() if k not in _ORDER_COLS and k != "node"}
            orows.append((run_id, node, i, _s(p.get("receipt_date"), 16), _s(p.get("release_date"), 16),
                          _s(p.get("need_date"), 16), _num(p.get("qty")),
                          int(p.get("late_days") or 0), _s(p.get("exception"), 64), _js(extra) if extra else None))
        for i, e in enumerate(nr.events):
            extra = {k: v for k, v in e.items() if k not in _EVENT_COLS}
            erows.append((run_id, node, i, _s(e.get("date"), 16), _s(e.get("kind"), 32), _num(e.get("qty")),
                          _s(e.get("ref")), _js(extra) if extra else None))
    return nrows, orows, erows


def _write_rows(c, nrows, orows, erows):
    for i in range(0, len(nrows), CHUNK):
        dbconn.executemany(c, "INSERT INTO plan_node (run_id, node, part, site, late_days, n_events, n_planned, "
                              "planned_qty, scrap, unmet, fence, exceptions) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                           nrows[i:i + CHUNK])
    for i in range(0, len(orows), CHUNK):
        dbconn.executemany(c, "INSERT INTO plan_order (run_id, node, seq, receipt_date, release_date, need_date, qty, "
                              "late_days, exception, extra) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)", orows[i:i + CHUNK])
    for i in range(0, len(erows), CHUNK):
        dbconn.executemany(c, "INSERT INTO plan_event (run_id, node, seq, `date`, kind, qty, ref, extra) "
                              "VALUES (%s,%s,%s,%s,%s,%s,%s,%s)", erows[i:i + CHUNK])


def record(load_id, sc, ip, mode=None, trigger=None, event_id=None, nodes=None, wait=False):
    """One run for scenario ``sc`` from planner ``ip``. ``mode`` defaults to
    the planner's last recompute mode; ``nodes`` to the nodes it recomputed
    (every node for a full plan). Returns the run id, or None when there is
    nothing to record (no generation, no result)."""
    if load_id is None or ip is None or ip.res is None:
        return None
    last = ip.last or {}
    mode = mode or last.get("mode") or "full"
    if nodes is None:
        nodes = list(ip.res.nodes) if mode in ("full", "restore") else list(ip.last_recomputed or [])
    if mode not in ("branch", "full", "restore") and not nodes:
        return None                                   # a change that reached nothing
    res = ip.res
    summ = res.summary()
    total = len(ip.graph.nodes) if ip.graph is not None else len(res.nodes)
    database = dbconn.DATABASE
    with db() as c:
        _ensure(c)
        cur = dbconn.execute(c, "INSERT INTO plan_run (load_id, sid, parent_sid, ts, mode, `trigger`, event_id, "
                                "recomputed, total_nodes, ms, planned, late, max_late_days, shortage_nodes, status) "
                                "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                             (int(load_id), sc.sid, sc.parent.sid if sc.parent is not None else None, _now(), mode,
                              _s(trigger, 255), event_id, len(nodes), total, float(last.get("ms") or 0.0),
                              int(summ["planned"]), int(summ["late"]), int(summ["max_late_days"]),
                              len(summ["shortage_nodes"]), "writing" if nodes else "done"))
        run_id = int(cur.lastrowid)
    if not nodes:
        return run_id
    from engine.mrp import get_index
    ix = get_index(sc)

    def work():
        nrows, orows, erows = _node_rows(run_id, nodes, res, sc, ix)
        with dbconn.using(database):
            with db() as c2:
                _write_rows(c2, nrows, orows, erows)
                dbconn.execute(c2, "UPDATE plan_run SET status = 'done' WHERE id = %s", (run_id,))

    if len(nodes) > ASYNC_ABOVE and not wait:
        th = threading.Thread(target=work, name=f"dbplan-{run_id}", daemon=True)
        with _LOCK:
            _THREADS.append(th)
        th.start()
    else:
        work()
    return run_id


def wait_all(timeout=None):
    """Tests / shutdown: block until background writes finished."""
    with _LOCK:
        ths = list(_THREADS)
    for th in ths:
        th.join(timeout)
    with _LOCK:
        _THREADS[:] = [t for t in _THREADS if t.is_alive()]


def has_runs(load_id):
    with db() as c:
        _ensure(c)
        return dbconn.one(c, "SELECT 1 AS x FROM plan_run WHERE load_id = %s LIMIT 1", (int(load_id),)) is not None


# ----------------------------------------------------------------- reading

def runs(load_id, sid=None, limit=200):
    with db() as c:
        _ensure(c)
        if sid:
            return dbconn.query(c, "SELECT * FROM plan_run WHERE load_id = %s AND sid = %s ORDER BY id DESC LIMIT %s",
                                (int(load_id), sid, int(limit)))
        return dbconn.query(c, "SELECT * FROM plan_run WHERE load_id = %s ORDER BY id DESC LIMIT %s",
                            (int(load_id), int(limit)))


def _chain_clauses(c, load_id, sid, at_run=None):
    """SQL predicate over plan_run rows that make up ``sid``'s state at run
    ``at_run`` (default: now): its own runs, then the parent's runs up to the
    marker run that created this branch, and so on up to the root."""
    parts, params = [], []
    cur, cap = sid, at_run
    seen = set()
    while cur is not None and cur not in seen:
        seen.add(cur)
        if cap is None:
            parts.append("(r.sid = %s)")
            params.extend([cur])
        else:
            parts.append("(r.sid = %s AND r.id <= %s)")
            params.extend([cur, int(cap)])
        mark = dbconn.one(c, "SELECT id, parent_sid FROM plan_run WHERE load_id = %s AND sid = %s AND mode = 'branch' "
                             "ORDER BY id LIMIT 1", (int(load_id), cur))
        if mark is None:
            break
        cur, cap = mark["parent_sid"], mark["id"]
    return "(" + " OR ".join(parts) + ")", params


def current_nodes(load_id, sid, at_run=None, nodes=None):
    """{node: run_id} -- the run whose plan_node row is the node's current
    (or as-of ``at_run``) result for the scenario."""
    with db() as c:
        _ensure(c)
        pred, params = _chain_clauses(c, load_id, sid, at_run)
        sql = (f"SELECT n.node, MAX(n.run_id) AS run_id FROM plan_node n JOIN plan_run r ON r.id = n.run_id "
               f"WHERE r.load_id = %s AND r.status = 'done' AND {pred}")
        p = [int(load_id)] + params
        if nodes:
            sql += " AND n.node IN (" + ",".join(["%s"] * len(nodes)) + ")"
            p.extend(nodes)
        sql += " GROUP BY n.node"
        return {r["node"]: int(r["run_id"]) for r in dbconn.query(c, sql, p)}


def node(load_id, sid, node_key, at_run=None):
    """The node's current (or as-of) planned receipts and events, from the database."""
    got = current_nodes(load_id, sid, at_run, [node_key])
    if node_key not in got:
        return None
    run_id = got[node_key]
    with db() as c:
        head = dbconn.one(c, "SELECT * FROM plan_node WHERE run_id = %s AND node = %s", (run_id, node_key))
        orders = dbconn.query(c, "SELECT * FROM plan_order WHERE run_id = %s AND node = %s ORDER BY seq", (run_id, node_key))
        events = dbconn.query(c, "SELECT * FROM plan_event WHERE run_id = %s AND node = %s ORDER BY seq", (run_id, node_key))
    for r in orders + events:
        if r.get("extra"):
            try:
                r.update(json.loads(r.pop("extra")))
            except ValueError:
                pass
    head["exceptions"] = json.loads(head["exceptions"]) if head.get("exceptions") else {}
    return {"run_id": run_id, "node": head, "planned": orders, "events": events}


def orders(load_id, sid, at_run=None, limit=500, late_only=False):
    """Current planned receipts of a scenario, joined to the run that produced each."""
    cur = current_nodes(load_id, sid, at_run)
    if not cur:
        return []
    pairs = list(cur.items())
    out = []
    with db() as c:
        for i in range(0, len(pairs), 500):
            chunk = pairs[i:i + 500]
            pred = " OR ".join(["(o.node = %s AND o.run_id = %s)"] * len(chunk))
            params = [x for pr in chunk for x in pr]
            sql = f"SELECT o.* FROM plan_order o WHERE {pred}"
            if late_only:
                sql += " AND o.late_days > 0"
            out.extend(dbconn.query(c, sql, params))
            if len(out) >= limit:
                break
    out.sort(key=lambda r: (r["node"], r["seq"]))
    for r in out:
        if r.get("extra"):
            try:
                r.update(json.loads(r.pop("extra")))
            except ValueError:
                pass
    return out[:limit]


def stats(load_id):
    with db() as c:
        _ensure(c)
        r = dbconn.one(c, "SELECT COUNT(*) AS runs, SUM(status='writing') AS writing FROM plan_run WHERE load_id = %s",
                       (int(load_id),))
        n = dbconn.one(c, "SELECT COUNT(*) AS n FROM plan_node n JOIN plan_run r ON r.id = n.run_id WHERE r.load_id = %s",
                       (int(load_id),))["n"]
        o = dbconn.one(c, "SELECT COUNT(*) AS n FROM plan_order o JOIN plan_run r ON r.id = o.run_id WHERE r.load_id = %s",
                       (int(load_id),))["n"]
        e = dbconn.one(c, "SELECT COUNT(*) AS n FROM plan_event e JOIN plan_run r ON r.id = e.run_id WHERE r.load_id = %s",
                       (int(load_id),))["n"]
        size = dbconn.query(c, "SELECT table_name AS name, data_length + index_length AS bytes FROM information_schema.tables "
                               "WHERE table_schema = DATABASE() AND table_name IN ('plan_run','plan_node','plan_order','plan_event')")
    return {"runs": int(r["runs"] or 0), "writing": int(r["writing"] or 0), "nodes": int(n), "orders": int(o),
            "events": int(e), "bytes": {x["name"]: int(x["bytes"]) for x in size}}
