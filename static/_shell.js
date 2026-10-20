/* ============================================================================
   DeltaSim app shell — shared nav + scenario picker + status bar
   ----------------------------------------------------------------------------
   HOW A PAGE ADOPTS THE SHELL (follow this literally; four edits per page)

   1) In <head>, BEFORE the page's own <style> block:

        <link rel="stylesheet" href="/static/_shell.css">

      Order matters: the shell loads first so the page's own rules still win.
      Rules that must beat legacy page CSS are scoped to `body.app` already.

   2) Wrap the page's whole visible content in the shell's content element.
      The page's existing outermost <div class="wrap"> … </div> becomes:

        <main class="app-main">
          <div class="wrap"> … unchanged page content … </div>
        </main>

      (`.app-main` strips `.wrap`'s max-width/padding, so content goes full
      width like a desktop tool. For a reading-heavy page keep the narrow
      column with `<main class="app-main narrow">`.)
      If a page has no `.app-main`, mount() creates one and moves the body's
      element children into it — correct, but explicit markup is preferred.

   3) DELETE the page's own `<div class="nav">…</div>` markup and its `.nav`
      CSS rules. One nav now lives here. (Defensive net: the shell hides
      `body.app > .nav` if the markup is left behind.)

   4) At the END of <body>, before the page's own <script>:

        <script src="/static/_shell.js"></script>
        <script>
          Shell.mount({ active: "data" });            // see NAV ids below
          Shell.scenarioPicker(null, sid => reload(sid));   // optional
          Shell.status();                                    // optional
        </script>

      `active` is a NAV id: index | workbook | demand | scenarios |
      concurrent | ctp | bench | network | data | arch.
      Omit it and the shell matches window.location.pathname instead.

   MIGRATION WARNING — `.btn`
      The nine legacy pages define `.btn` as the ACCENT button. In the shell
      `.btn` is the NEUTRAL button and `.btn.primary` is the accent one (that
      is what real toolbars look like). A page that drops its own `.btn` rule
      must add `class="btn primary"` to the buttons that used to be accent.

   SERVER — these two files need routes (app.py has no StaticFiles mount):

        @app.get("/static/_shell.css")
        def p_shell_css(): return page("_shell.css")

        @app.get("/static/_shell.js")
        def p_shell_js(): return page("_shell.js")

   PUBLIC API (plain globals on window.Shell, no modules, no dependencies)
      Shell.mount({active})            -> {top, rail, scenario, status, actions, main}
      Shell.scenarioPicker(el, onChange) -> <select>   (el defaults to the top bar slot)
      Shell.status(el)                 -> element      (el defaults to the top bar slot)
      Shell.refreshStatus()            -> Promise<state>   re-reads GET /api/state
      Shell.sid()                      -> current scenario id (e.g. "s0")
      Shell.setSid(sid)                -> set it programmatically (fires the event)
      Shell.api(path, opts)            -> Promise<json>, throws Error with server message
      Shell.banner(msg, kind)          -> show a banner ("error"|"warn"|"ok"|"info")
      Shell.clearBanner()
      Shell.fmt(n, dec)                -> thousands-separated string ("—" when empty)
      Shell.esc(s)                     -> HTML-escaped string
      Shell.state                      -> last GET /api/state payload, or null
      Shell.NAV                        -> the nav table (add a page = add one line)

      Scenario changes also fire on document:
        document.addEventListener("shell:scenario", e => e.detail.sid)
   ========================================================================= */

(function (w, d) {
  "use strict";

  /* ------------------------------------------------------------- nav table */
  /* Add a page = add one line here. `group` starts a new rail section. */
  var NAV = [
    { id: "index",      label: "總覽",     href: "/overview",        icon: "home",      group: "概況" },
    { id: "workbook",   label: "儀表板",   href: "/workbook",   icon: "tiles" },
    { id: "demand",     label: "需求轉換", href: "/demand",     icon: "funnel",    group: "規劃作業" },
    { id: "scenarios",  label: "情境模擬", href: "/scenarios",  icon: "branch" },
    { id: "concurrent", label: "併行規劃", href: "/concurrent", icon: "users" },
    { id: "ctp",        label: "接單試算", href: "/ctp",        icon: "check" },
    { id: "bench",      label: "效能實測", href: "/bench",      icon: "bolt",      group: "系統與資料" },
    { id: "network",    label: "供應網路", href: "/network",    icon: "network" },
    { id: "data",       label: "資料瀏覽", href: "/data",       icon: "table" },
    { id: "arch",       label: "技術架構", href: "/arch",       icon: "layers" }
  ];

  /* 16x16 stroke icons, drawn inline so the page loads no external assets. */
  var ICONS = {
    home:    '<path d="M2 6.6 8 1.8l6 4.8V14H2z"/><path d="M6.2 14V9.4h3.6V14"/>',
    tiles:   '<rect x="1.9" y="1.9" width="5" height="4.6" rx=".8"/><rect x="9.1" y="1.9" width="5" height="8.3" rx=".8"/><rect x="1.9" y="8.6" width="5" height="5.5" rx=".8"/>',
    funnel:  '<path d="M1.9 2.5h12.2L9.3 8.1v4.9l-2.6-1.5V8.1z"/>',
    branch:  '<circle cx="4" cy="3.1" r="1.5"/><path d="M4 4.6v4.6a2.4 2.4 0 0 0 2.4 2.4h5.3"/><path d="M9.7 9.3l2.4 2.3-2.4 2.3"/>',
    users:   '<circle cx="5.7" cy="5.3" r="2.1"/><path d="M1.9 13.4c0-2.1 1.7-3.6 3.8-3.6s3.8 1.5 3.8 3.6"/><path d="M10.7 4.1a2.1 2.1 0 0 1 0 4.1"/><path d="M11.5 10c1.6.4 2.6 1.6 2.6 3.4"/>',
    check:   '<path d="M5.5 2.6H3.7a.9.9 0 0 0-.9.9v9.6a.9.9 0 0 0 .9.9h8.6a.9.9 0 0 0 .9-.9V3.5a.9.9 0 0 0-.9-.9h-1.8"/><rect x="5.4" y="1.3" width="5.2" height="2.4" rx=".7"/><path d="M5.8 9.1l1.7 1.8 3.2-3.7"/>',
    bolt:    '<path d="M9.3 1.5 4.1 8.7h3.1l-.8 5.8L11.9 7H8.5z"/>',
    network: '<circle cx="3.3" cy="3.4" r="1.6"/><circle cx="12.7" cy="3.4" r="1.6"/><circle cx="8" cy="12.6" r="1.6"/><path d="M4.9 3.4h6.2M4.3 4.8 7.1 11.2M11.7 4.8 8.9 11.2"/>',
    table:   '<rect x="1.9" y="2.6" width="12.2" height="10.8" rx=".9"/><path d="M1.9 6.2h12.2M6.2 6.2v7.2M10 6.2v7.2"/>',
    layers:  '<path d="M8 1.7 14.1 4.6 8 7.5 1.9 4.6z"/><path d="M1.9 8l6.1 2.9L14.1 8"/><path d="M1.9 11.4l6.1 2.9 6.1-2.9"/>',
    burger:  '<path d="M2.2 4.3h11.6M2.2 8h11.6M2.2 11.7h11.6"/>'
  };

  function svg(name) {
    return '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.3" ' +
      'stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">' +
      (ICONS[name] || ICONS.tiles) + "</svg>";
  }

  /* ------------------------------------------------------------- utilities */
  var LS_KEY = "deltasim.sid";

  function esc(s) {
    if (s === null || s === undefined) return "";
    return String(s)
      .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;").replace(/'/g, "&#39;");
  }

  /* Thousands separators; pair with the `.tnum` / `.num` classes for tabular
     figures. Returns an em dash for empty values so grids stay aligned. */
  function fmt(n, dec) {
    if (n === null || n === undefined || n === "") return "—";
    var x = typeof n === "number" ? n : Number(n);
    if (!isFinite(x)) return typeof n === "string" ? n : "—";
    var p = dec;
    if (p === undefined || p === null) {
      var a = Math.abs(x);
      p = Number.isInteger(x) ? 0 : (a < 10 ? 2 : (a < 1000 ? 1 : 0));
    }
    try {
      return x.toLocaleString("en-US", { minimumFractionDigits: p, maximumFractionDigits: p });
    } catch (e) {
      var s = x.toFixed(p), parts = s.split(".");
      parts[0] = parts[0].replace(/\B(?=(\d{3})+(?!\d))/g, ",");
      return parts.join(".");
    }
  }

  function lsGet(k) { try { return w.localStorage.getItem(k); } catch (e) { return null; } }
  function lsSet(k, v) { try { w.localStorage.setItem(k, v); } catch (e) { /* private mode */ } }

  function node(tag, cls, html) {
    var el = d.createElement(tag);
    if (cls) el.className = cls;
    if (html !== undefined) el.innerHTML = html;
    return el;
  }

  function resolve(el, fallbackId) {
    if (typeof el === "string") return d.querySelector(el);
    if (el && el.nodeType === 1) return el;
    return fallbackId ? d.getElementById(fallbackId) : null;
  }

  /* --------------------------------------------------------------- fetch */
  /* Returns parsed JSON. On failure throws an Error whose message carries the
     server's own wording (FastAPI's `detail`, or this app's `error` key), plus
     err.status / err.offline / err.path / err.body for callers that care. */
  async function api(path, opts) {
    opts = opts || {};
    var init = {
      method: opts.method || (opts.json !== undefined ? "POST" : "GET"),
      headers: Object.assign({ "Content-Type": "application/json" }, opts.headers || {})
    };
    if (opts.json !== undefined) init.body = JSON.stringify(opts.json);
    else if (opts.body !== undefined) init.body = opts.body;
    if (opts.signal) init.signal = opts.signal;

    var res;
    try {
      res = await fetch(path, init);
    } catch (e) {
      if (e && e.name === "AbortError") throw e;
      var off = new Error("連線失敗 " + path + " — " + ((e && e.message) || e));
      off.offline = true; off.path = path;
      throw off;
    }

    var txt = await res.text();
    var body = null;
    if (txt) { try { body = JSON.parse(txt); } catch (e2) { body = null; } }

    if (!res.ok) {
      var msg = body && (body.detail || body.error || body.message);
      if (msg && typeof msg !== "string") msg = JSON.stringify(msg);
      if (!msg) msg = txt ? txt.slice(0, 220) : "";
      var err = new Error(path + " 回應 " + res.status + (res.statusText ? " " + res.statusText : "") +
        (msg ? " — " + msg : ""));
      err.status = res.status; err.path = path; err.body = body;
      throw err;
    }
    if (body === null) {
      var bad = new Error(path + " 回傳的不是 JSON");
      bad.status = res.status; bad.path = path;
      throw bad;
    }
    return body;
  }

  /* ---------------------------------------------------------------- mount */
  var slots = { top: null, rail: null, scenario: null, status: null, actions: null, main: null };
  var mounted = false;

  function activeFromPath() {
    var p = (w.location.pathname || "/").replace(/\/+$/, "") || "/";
    for (var i = 0; i < NAV.length; i++) if (NAV[i].href === p) return NAV[i].id;
    return null;
  }

  function buildRail(activeId) {
    var rail = node("nav", "app-rail");
    rail.id = "shell-rail";
    rail.setAttribute("aria-label", "主導覽");
    var html = "";
    for (var i = 0; i < NAV.length; i++) {
      var it = NAV[i];
      if (it.group) html += '<div class="rail-grp">' + esc(it.group) + "</div>";
      var on = it.id === activeId;
      html += '<a class="rail-a' + (on ? " on" : "") + '" href="' + esc(it.href) +
        '" data-nav="' + esc(it.id) + '"' + (on ? ' aria-current="page"' : "") + ">" +
        '<span class="ic">' + svg(it.icon) + "</span>" +
        '<span class="tx">' + esc(it.label) + "</span></a>";
    }
    html += '<div class="rail-foot">自建模擬引擎 PoC<br>in-memory ＋ scenario delta</div>';
    rail.innerHTML = html;
    return rail;
  }

  function buildTop() {
    var top = node("header", "app-top");
    top.id = "shell-top";
    top.setAttribute("role", "banner");
    top.innerHTML =
      '<button class="app-burger" id="shell-burger" type="button" aria-label="切換主導覽" ' +
      'aria-expanded="false" aria-controls="shell-rail">' + svg("burger") + "</button>" +
      '<a class="app-brand" href="/overview">Delta<b>Sim</b></a>' +
      '<span class="app-sub">供應鏈模擬規劃平台</span>' +
      '<div class="app-top-slot" id="shell-scenario"></div>' +
      '<div class="sp"></div>' +
      '<div class="app-top-slot" id="shell-status"></div>' +
      '<div class="app-top-slot" id="shell-actions"></div>';
    return top;
  }

  /* Only used when a page has not wrapped its content in <main class="app-main">. */
  function autoWrapMain() {
    var main = node("main", "app-main");
    var keep = { SCRIPT: 1, STYLE: 1, LINK: 1, TEMPLATE: 1, NOSCRIPT: 1 };
    var kids = Array.prototype.slice.call(d.body.childNodes);
    for (var i = 0; i < kids.length; i++) {
      var n = kids[i];
      if (n.nodeType === 1 && keep[n.tagName]) continue;
      if (n.nodeType === 3 && !n.nodeValue.trim()) continue;
      main.appendChild(n);
    }
    d.body.appendChild(main);
    return main;
  }

  function wireBurger() {
    var burger = d.getElementById("shell-burger");
    var scrim = d.querySelector(".app-scrim");
    if (!burger) return;

    function setOpen(open) {
      d.body.classList.toggle("rail-open", !!open);
      burger.setAttribute("aria-expanded", open ? "true" : "false");
      if (scrim) scrim.hidden = !open;
    }
    burger.addEventListener("click", function () {
      setOpen(!d.body.classList.contains("rail-open"));
    });
    if (scrim) scrim.addEventListener("click", function () { setOpen(false); });
    d.addEventListener("keydown", function (e) {
      if (e.key === "Escape" && d.body.classList.contains("rail-open")) setOpen(false);
    });
    if (slots.rail) slots.rail.addEventListener("click", function (e) {
      if (e.target.closest && e.target.closest(".rail-a")) setOpen(false);
    });
    w.addEventListener("resize", function () {
      if (w.innerWidth >= 900 && d.body.classList.contains("rail-open")) setOpen(false);
    });
    setOpen(false);
  }

  function mount(opts) {
    opts = opts || {};
    if (mounted) return slots;

    var activeId = opts.active || activeFromPath();
    d.body.classList.add("app");

    var main = d.querySelector(".app-main") || autoWrapMain();
    var top = buildTop();
    var rail = buildRail(activeId);
    var scrim = node("div", "app-scrim");
    scrim.hidden = true;

    /* Chrome goes ahead of everything already in the body. */
    d.body.insertBefore(scrim, d.body.firstChild);
    d.body.insertBefore(rail, d.body.firstChild);
    d.body.insertBefore(top, d.body.firstChild);

    slots.top = top;
    slots.rail = rail;
    slots.main = main;
    slots.scenario = d.getElementById("shell-scenario");
    slots.status = d.getElementById("shell-status");
    slots.actions = d.getElementById("shell-actions");

    wireBurger();
    mounted = true;
    return slots;
  }

  /* ------------------------------------------------------------- scenario */
  var state = null;            /* last GET /api/state payload */
  var curSid = lsGet(LS_KEY) || "";
  var pickers = [];            /* <select> elements to keep in sync */
  var statusEls = [];          /* status readouts to keep in sync */

  function scenarioList() {
    return (state && Array.isArray(state.scenarios)) ? state.scenarios : [];
  }

  function scenarioOf(sid) {
    var list = scenarioList();
    for (var i = 0; i < list.length; i++) if (list[i].sid === sid) return list[i];
    return null;
  }

  function sid() {
    var list = scenarioList();
    if (!list.length) return curSid || "s0";
    if (curSid && scenarioOf(curSid)) return curSid;
    for (var i = 0; i < list.length; i++) if (!list[i].parent) return list[i].sid;
    return list[0].sid;
  }

  function label(s) {
    var t = s.sid + " · " + (s.name || s.sid);
    if (s.owner) t += " · " + s.owner;
    if (s.delta_cells) t += " · Δ" + fmt(s.delta_cells, 0);
    return t;
  }

  function paintPickers() {
    var cur = sid(), list = scenarioList();
    for (var i = 0; i < pickers.length; i++) {
      var sel = pickers[i];
      if (!sel.isConnected) continue;
      if (!list.length) {
        sel.innerHTML = '<option value="">尚未載入資料</option>';
        sel.disabled = true;
        continue;
      }
      var html = "";
      for (var j = 0; j < list.length; j++) {
        var s = list[j];
        html += '<option value="' + esc(s.sid) + '"' + (s.sid === cur ? " selected" : "") + ">" +
          esc(label(s)) + "</option>";
      }
      sel.innerHTML = html;
      sel.disabled = false;
      sel.value = cur;
    }
  }

  function emitScenario(next) {
    curSid = next;
    lsSet(LS_KEY, next);
    paintPickers();
    paintStatus();
    try {
      d.dispatchEvent(new CustomEvent("shell:scenario", { detail: { sid: next } }));
    } catch (e) { /* very old browsers: the callback below still runs */ }
  }

  /* `el` may be an element, a selector, or null for the top bar slot. */
  function scenarioPicker(el, onChange) {
    var host = resolve(el, "shell-scenario");
    if (!host) return null;

    var sel;
    if (host.tagName === "SELECT") {
      sel = host;
      if (!sel.classList.contains("select")) sel.classList.add("select");
    } else {
      host.innerHTML = '<span class="lb">情境</span>';
      sel = node("select", "select w-lg");
      sel.setAttribute("aria-label", "選擇規劃情境");
      host.appendChild(sel);
    }
    sel.innerHTML = '<option value="">讀取中…</option>';
    pickers.push(sel);

    sel.addEventListener("change", function () {
      var next = sel.value;
      if (!next || next === curSid) return;
      emitScenario(next);
      if (typeof onChange === "function") onChange(next);
    });

    if (state) paintPickers(); else refreshStatus();
    return sel;
  }

  function setSid(next) {
    if (!next || next === curSid) return;
    emitScenario(next);
  }

  /* --------------------------------------------------------------- status */
  /* Compact readout: dataset, table count, node count, base memory, last
     recompute. Table names are never hardcoded — everything is read from
     GET /api/state, which the schema migration keeps as its own contract. */
  function tableCount() {
    if (!state) return null;
    if (Array.isArray(state.tables)) return state.tables.length;
    if (state.counts) return Object.keys(state.counts).length;
    return null;
  }

  function nodeCount() {
    var list = scenarioList();
    for (var i = 0; i < list.length; i++) {
      var r = list[i].last_recompute;
      if (r && typeof r.total_nodes === "number") return r.total_nodes;
    }
    return null;
  }

  function lastRecompute() {
    var s = scenarioOf(sid()) || scenarioList()[0];
    var r = s && s.last_recompute;
    if (!r || typeof r.ms !== "number") return "—";
    var mode = r.mode === "incremental" ? "增量" : (r.mode === "full" ? "全量" : (r.mode || ""));
    return mode + " " + fmt(r.ms, 0) + " ms · " + fmt(r.recomputed, 0) + " 節點";
  }

  function statHtml(k, v, opt, plain) {
    return '<span class="stat"' + (opt ? ' data-opt="' + opt + '"' : "") + ">" +
      '<span class="k">' + esc(k) + '</span><span class="v' + (plain ? " t" : "") + '">' +
      esc(v) + "</span></span>";
  }

  function paintStatus() {
    for (var i = statusEls.length - 1; i >= 0; i--) {
      var host = statusEls[i];
      if (!host.isConnected) { statusEls.splice(i, 1); continue; }

      if (!state) {
        host.innerHTML = '<span class="loading"><span class="spinner"></span>讀取狀態…</span>';
        continue;
      }
      if (!state.loaded) {
        host.innerHTML = '<span class="badge warn">尚未載入資料</span>' +
          '<a class="btn xs" href="/overview">前往載入</a>';
        continue;
      }
      var tc = tableCount(), nc = nodeCount();
      host.innerHTML = '<span class="shell-stats">' +
        '<span class="stat"><span class="dot ok"></span>' +
          '<span class="v t">' + esc(state.preset || "—") + "</span></span>" +
        statHtml("表", tc === null ? "—" : fmt(tc, 0), "1") +
        statHtml("節點", nc === null ? "—" : fmt(nc, 0)) +
        statHtml("常駐", fmt(state.base_mem_mb, 2) + " MB", "1") +
        statHtml("最近重算", lastRecompute(), "2", true) +
        statHtml("基準日", state.today || "—", "2", true) +
        "</span>";
    }
  }

  function status(el) {
    var host = resolve(el, "shell-status");
    if (!host) return null;
    if (statusEls.indexOf(host) < 0) statusEls.push(host);
    paintStatus();
    if (!state) refreshStatus();
    return host;
  }

  var inflight = null;

  function refreshStatus() {
    if (inflight) return inflight;
    inflight = api("/api/state").then(function (st) {
      state = st;
      Shell.state = st;
      if (curSid && !scenarioOf(curSid)) curSid = "";      /* stale localStorage */
      if (!curSid) curSid = sid();
      paintPickers();
      paintStatus();
      inflight = null;
      return st;
    }).catch(function (e) {
      inflight = null;
      for (var i = 0; i < statusEls.length; i++) {
        if (statusEls[i].isConnected) {
          statusEls[i].innerHTML = '<span class="badge warn">狀態讀取失敗</span>';
        }
      }
      throw e;
    });
    return inflight;
  }

  /* --------------------------------------------------------------- banner */
  var TITLES = { error: "錯誤", warn: "注意", ok: "完成", info: "說明" };

  function bannerHost() {
    var b = d.getElementById("shell-banner");
    if (b) return b;
    b = node("div", "banner");
    b.id = "shell-banner";
    b.setAttribute("role", "status");
    b.innerHTML = '<span class="bt"></span><span class="bm"></span>' +
      '<button class="bx" type="button" aria-label="關閉">&times;</button>';
    b.querySelector(".bx").addEventListener("click", clearBanner);
    var main = slots.main || d.querySelector(".app-main") || d.body;
    main.insertBefore(b, main.firstChild);
    return b;
  }

  function banner(msg, kind) {
    var k = kind || "error";
    var b = bannerHost();
    b.className = "banner" + (k === "error" ? "" : " " + k);
    b.querySelector(".bt").textContent = TITLES[k] || TITLES.error;
    b.querySelector(".bm").textContent = (msg && msg.message) ? msg.message : String(msg == null ? "" : msg);
    b.hidden = false;
    return b;
  }

  function clearBanner() {
    var b = d.getElementById("shell-banner");
    if (b) b.hidden = true;
  }

  /* ----------------------------------------------------------------- export */
  var Shell = {
    NAV: NAV,
    ICONS: ICONS,
    icon: svg,
    mount: mount,
    scenarioPicker: scenarioPicker,
    status: status,
    refreshStatus: refreshStatus,
    sid: sid,
    setSid: setSid,
    scenario: function () { return scenarioOf(sid()); },
    api: api,
    banner: banner,
    clearBanner: clearBanner,
    fmt: fmt,
    esc: esc,
    state: null,
    slots: slots
  };

  w.Shell = Shell;
})(window, document);
