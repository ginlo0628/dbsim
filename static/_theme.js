/* DeltaSim theme switch.
 *
 * Runs in <head>, before the body paints, so a dark-mode reload never flashes
 * white. The button is injected once the DOM exists: into the page's own nav
 * when there is one, otherwise floating top-right.
 *
 * Storage can throw (private window, blocked site data), so every access is
 * guarded and the page simply defaults to light when it does.
 */
(function () {
  var KEY = "deltasim.theme";

  function read() {
    try { return localStorage.getItem(KEY); } catch (e) { return null; }
  }
  function write(v) {
    try { localStorage.setItem(KEY, v); } catch (e) { /* ignore */ }
  }

  function preferred() {
    var saved = read();
    if (saved === "dark" || saved === "light") return saved;
    try {
      if (window.matchMedia && matchMedia("(prefers-color-scheme: dark)").matches) {
        return "dark";
      }
    } catch (e) { /* ignore */ }
    return "light";
  }

  function apply(mode) {
    document.documentElement.setAttribute("data-theme", mode);
    var b = document.querySelector(".theme-toggle");
    if (b) {
      var dark = mode === "dark";
      b.querySelector(".ic").textContent = dark ? "☾" : "☀";
      b.querySelector(".lb").textContent = dark ? "暗色" : "亮色";
      b.setAttribute("aria-pressed", dark ? "true" : "false");
      b.title = dark ? "切換到亮色" : "切換到暗色";
    }
  }

  apply(preferred());                       // before first paint

  function mountButton() {
    if (document.querySelector(".theme-toggle")) return;
    var btn = document.createElement("button");
    btn.type = "button";
    btn.className = "theme-toggle";
    btn.setAttribute("aria-label", "切換亮色／暗色");
    btn.innerHTML = '<span class="ic">☀</span><span class="lb">亮色</span>';
    btn.addEventListener("click", function () {
      var next = document.documentElement.getAttribute("data-theme") === "dark"
        ? "light" : "dark";
      write(next);
      apply(next);
      window.dispatchEvent(new CustomEvent("deltasim:theme", { detail: next }));
    });

    // Prefer the inner nav row so the control lines up with the links.
    // querySelector with a comma list returns the first match in DOCUMENT
    // order, which would hand back the outer wrapper -- so try in priority
    // order instead.
    var host = null;
    var tries = [".nav .nav-in", ".nav .inner", "nav .inner", ".topbar",
                 ".nav-in", ".nav", "nav"];
    for (var i = 0; i < tries.length && !host; i++) {
      host = document.querySelector(tries[i]);
    }
    if (host) {
      host.appendChild(btn);
    } else {
      btn.classList.add("float");
      document.body.appendChild(btn);
    }
    apply(document.documentElement.getAttribute("data-theme") || "light");
  }

  /* Freeze the identifying column on any table that is wider than the box it
   * sits in. Doing it by measurement rather than by hand means a grid earns
   * the frozen column exactly when scrolling sideways would otherwise lose
   * you the row you were reading. */
  function freezeWideGrids() {
    document.querySelectorAll("table").forEach(function (t) {
      var box = t.parentElement;
      if (!box) return;
      var wide = t.scrollWidth > box.clientWidth + 4;
      t.classList.toggle("grid--freeze", wide);
    });
  }

  function watchGrids() {
    freezeWideGrids();
    try {
      var mo = new MutationObserver(function () {
        clearTimeout(watchGrids._t);
        watchGrids._t = setTimeout(freezeWideGrids, 120);
      });
      mo.observe(document.body, { childList: true, subtree: true });
      window.addEventListener("resize", function () {
        clearTimeout(watchGrids._r);
        watchGrids._r = setTimeout(freezeWideGrids, 150);
      });
    } catch (e) { /* ignore */ }
  }

  /* A page embedded as an iframe (the React workspace hosts the PoC pages
   * that way) must follow the host's toggle. localStorage is shared across
   * same-origin documents and the `storage` event fires in every OTHER
   * document when one of them writes, so listening here keeps an iframe in
   * step without any message-passing. */
  window.addEventListener("storage", function (e) {
    if (e.key === KEY && (e.newValue === "dark" || e.newValue === "light")) {
      apply(e.newValue);
    }
  });

  function boot() { mountButton(); watchGrids(); }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", boot);
  } else {
    boot();
  }
})();
