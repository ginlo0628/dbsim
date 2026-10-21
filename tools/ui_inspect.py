# -*- coding: utf-8 -*-
"""Run the taste-skill inspector (docs/UI-STYLE.md) against the running app,
logged in, so the app screens behind /api/login can be measured.

    python tools/ui_inspect.py [path ...] [--out DIR] [--widths 1440,390] [--allow rule,rule]

Paths default to the main screens. Needs Node 22+, Chrome/Edge, the skill at
%USERPROFILE%/.claude/skills/design-taste-frontend (or TASTE_SKILL), the server
on DBSIM_URL (default http://127.0.0.1:8030) and the admin password in
DELTASIM_ADMIN_PASSWORD (default admin123). The skill's inspect.mjs has no way
to log in, so a copy of its scripts folder is made in a temp dir with one
`--cookie name=value` flag added; the skill itself is never modified.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import urllib.request

SKILL = os.environ.get("TASTE_SKILL") or os.path.join(os.path.expanduser("~"), ".claude", "skills", "design-taste-frontend")
BASE = os.environ.get("DBSIM_URL", "http://127.0.0.1:8030")
DEFAULT_PATHS = ["/app/", "/app/scenarios", "/app/workbooks", "/app/workbooks/wb1", "/app/balance", "/app/demand", "/app/bop", "/app/dashboards", "/app/admin"]
# AG-Grid paints pinned cells with a white-to-white gradient (its opacity trick); it is flat to the eye
ALLOW_DEFAULT = "gradient"


def login():
    pw = os.environ.get("DELTASIM_ADMIN_PASSWORD", "admin123")
    req = urllib.request.Request(BASE + "/api/login", data=json.dumps({"username": "admin", "password": pw}).encode(),
                                 headers={"Content-Type": "application/json"})
    return json.load(urllib.request.urlopen(req, timeout=60))["token"]


def patched_scripts(tmp):
    src = os.path.join(SKILL, "scripts")
    if not os.path.isdir(src):
        sys.exit(f"taste skill not found at {SKILL}; install it first (see docs/UI-STYLE.md)")
    dst = os.path.join(tmp, "scripts")
    shutil.copytree(src, dst)
    p = os.path.join(dst, "inspect.mjs")
    s = open(p, encoding="utf-8").read()
    a = "const asJson = has('json');"
    b = a + "\nconst cookieArg = flag('cookie', '');"
    assert s.count(a) == 1, "inspect.mjs changed upstream; update tools/ui_inspect.py"
    s = s.replace(a, b)
    a = "    const how = await page.goto(url, { timeoutMs: 30000, settleMs: 600 });"
    b = ("    if (cookieArg) { const i = cookieArg.indexOf('='); await page.send('Network.setCookie', "
         "{ name: cookieArg.slice(0, i), value: cookieArg.slice(i + 1), url, httpOnly: true }); }\n"
         "    const how = await page.goto(url, { timeoutMs: 30000, settleMs: 2500 });")
    assert s.count(a) == 1, "inspect.mjs changed upstream; update tools/ui_inspect.py"
    s = s.replace(a, b)
    open(p, "w", encoding="utf-8", newline="\n").write(s)
    return p


def main(argv):
    out = ".taste-skill/inspect"
    widths = "1440,390"
    allow = ALLOW_DEFAULT
    paths = []
    it = iter(argv)
    for a in it:
        if a == "--out":
            out = next(it)
        elif a == "--widths":
            widths = next(it)
        elif a == "--allow":
            allow = next(it)
        else:
            paths.append(a)
    paths = paths or DEFAULT_PATHS
    tok = login()
    with tempfile.TemporaryDirectory() as tmp:
        script = patched_scripts(tmp)
        worst = 0
        for path in paths:
            name = path.strip("/").replace("app/", "").replace("/", "_") or "home"
            print(f"=== {path}")
            r = subprocess.run(["node", script, BASE + path, "--app", "--cookie", "ds_session=" + tok,
                                "--out", os.path.join(out, name), "--widths", widths, "--allow", allow],
                               capture_output=True, text=True, encoding="utf-8", errors="replace")
            for line in (r.stdout + r.stderr).splitlines():
                if line.lstrip().startswith("[") or line.startswith("RESULT") or line.startswith("FINDINGS"):
                    print(line)
            worst = max(worst, r.returncode)
    return worst


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
