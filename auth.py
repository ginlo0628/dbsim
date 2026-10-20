"""Users, passwords and session tokens (CONTRACTS.md §35).

Everything lives in two small files under data/ (both git-ignored):

  data/users.json  {"users": [{"username","name","role","salt","hash","created_at"}]}
                   pbkdf2_hmac-sha256, 100k rounds, one random salt per user.
                   Seeded with admin/admin123 and planner/planner123 when missing
                   (DELTASIM_ADMIN_PASSWORD / DELTASIM_PLANNER_PASSWORD override).
  data/.secret     32 random bytes (hex); generated on first use.

A token is  base64url(json{"u": username, "exp": epoch}) + "." + hmac_sha256_hex
and is valid for 12 hours. Nothing here knows about HTTP; app.py wires it to
the Authorization header / ds_session cookie.

The module-level Path constants are looked up at call time on purpose, so a
test can point them at a temp directory with monkeypatch.
"""
import base64
import hashlib
import hmac
import json
import os
import secrets
import time
from datetime import datetime, timezone
from pathlib import Path

from dbfs import DbPath

ROOT = Path(__file__).parent
# DB edition: the documents live in MariaDB (dbfs.files); tests still point
# these at real Paths in a temp directory
USERS_FILE = DbPath("users.json")
SECRET_FILE = DbPath(".secret")

TOKEN_TTL = 12 * 3600
PBKDF2_ROUNDS = 100_000
ROLES = ("planner", "admin", "am", "buod", "ppd")     # §58: am/buod/ppd plan like a planner
COOKIE = "ds_session"

_cache = {}          # str(path) -> (mtime_ns, users list)
_secret_cache = {}   # str(path) -> bytes


def now_iso():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


# ------------------------------------------------------------------ passwords

def hash_password(password, salt_hex):
    dk = hashlib.pbkdf2_hmac("sha256", str(password).encode("utf-8"),
                             bytes.fromhex(salt_hex), PBKDF2_ROUNDS)
    return dk.hex()


def _new_user(username, name, role, password):
    salt = secrets.token_hex(16)
    return {"username": username, "name": name, "role": role,
            "salt": salt, "hash": hash_password(password, salt),
            "created_at": now_iso()}


SEED_NAMES = {"admin": "Administrator", "planner": "Planner",
              "am": "Account Manager", "buod": "BUOD Planner"}
_LEGACY_SEED_NAMES = {"admin": "管理員", "planner": "規劃人員"}   # what older files were seeded with
# §58 seed accounts: (username, role, env var for the password, default password)
SEED_ACCOUNTS = (
    ("admin", "admin", "DELTASIM_ADMIN_PASSWORD", "admin123"),
    ("planner", "planner", "DELTASIM_PLANNER_PASSWORD", "planner123"),
    ("am", "am", "DELTASIM_AM_PASSWORD", "am123"),
    ("buod", "buod", "DELTASIM_BUOD_PASSWORD", "buod123"),
)


def _seed_user(username, role, env, default):
    return _new_user(username, SEED_NAMES[username], role, os.environ.get(env) or default)


def _seed():
    return [_seed_user(*acc) for acc in SEED_ACCOUNTS]


_seeded = {}   # str(USERS_FILE) -> usernames the system has ever seeded into that file


def _add_missing_seed_accounts(users, seeded):
    """§58: a users.json from before the am/buod accounts existed gets them --
    once. An account the system already seeded and an admin then deleted is
    not resurrected, which is why the file remembers `seed_accounts`."""
    have = {u.get("username") for u in users}
    added = False
    for acc in SEED_ACCOUNTS:
        if acc[0] not in have and acc[0] not in seeded:
            users.append(_seed_user(*acc))
            added = True
    seeded.update(acc[0] for acc in SEED_ACCOUNTS)
    return added


def _upgrade_seed_names(users):
    """§53: a seeded account whose display name is still the original Chinese
    one gets the English name; anything the admin renamed is left alone."""
    changed = False
    for u in users:
        legacy = _LEGACY_SEED_NAMES.get(u.get("username"))
        if legacy and u.get("name") == legacy:
            u["name"] = SEED_NAMES[u["username"]]
            changed = True
    return changed


# ---------------------------------------------------------------------- store

def _write_users(users, seeded=None):
    key = str(USERS_FILE)
    if seeded is not None:
        _seeded[key] = set(seeded)
    marker = sorted(_seeded.get(key) or {acc[0] for acc in SEED_ACCOUNTS})
    USERS_FILE.parent.mkdir(parents=True, exist_ok=True)
    USERS_FILE.write_text(json.dumps({"users": users, "seed_accounts": marker},
                                     ensure_ascii=False, indent=1), encoding="utf-8")
    _cache.pop(key, None)


def load_users():
    """All user records (with salt/hash). Seeds the file when it is missing."""
    key = str(USERS_FILE)
    if not USERS_FILE.exists():
        users = _seed()
        _write_users(users, seeded={acc[0] for acc in SEED_ACCOUNTS})
        return users
    try:
        mtime = USERS_FILE.stat().st_mtime_ns
    except OSError:
        mtime = None
    hit = _cache.get(key)
    if hit is not None and hit[0] == mtime:
        return hit[1]
    try:
        blob = json.loads(USERS_FILE.read_text(encoding="utf-8"))
        users = [u for u in blob.get("users", []) if u.get("username")]
        marker = blob.get("seed_accounts")
    except (OSError, ValueError):
        users, marker = [], None
    if not users:
        users = _seed()
        _write_users(users, seeded={acc[0] for acc in SEED_ACCOUNTS})
        return users
    # a pre-v12 file has no marker: admin / planner were its seeds
    seeded = set(marker) if marker else {"admin", "planner"}
    renamed = _upgrade_seed_names(users)
    if _add_missing_seed_accounts(users, seeded) or renamed or not marker:
        _write_users(users, seeded=seeded)
        return users
    _seeded[key] = seeded
    _cache[key] = (mtime, users)
    return users


def save_users(users):
    _write_users(list(users))


def public(u):
    """The part of a user record that may leave the server."""
    return {"username": u["username"], "name": u.get("name") or u["username"],
            "role": u.get("role") or "planner",
            "created_at": u.get("created_at")}


def find(username):
    for u in load_users():
        if u["username"] == username:
            return u
    return None


def verify(username, password):
    u = find(username)
    if u is None:
        return None
    if not hmac.compare_digest(hash_password(password, u["salt"]), u["hash"]):
        return None
    return u


def set_password(username, password):
    users = load_users()
    for u in users:
        if u["username"] == username:
            u["salt"] = secrets.token_hex(16)
            u["hash"] = hash_password(password, u["salt"])
            save_users(users)
            return True
    return False


def create(username, name, role, password):
    users = load_users()
    if any(u["username"] == username for u in users):
        raise ValueError(f"user {username} already exists")
    u = _new_user(username, name or username, role, password)
    users.append(u)
    save_users(users)
    return u


def delete(username):
    users = load_users()
    keep = [u for u in users if u["username"] != username]
    if len(keep) == len(users):
        return False
    save_users(keep)
    return True


def admins():
    return [u for u in load_users() if u.get("role") == "admin"]


# --------------------------------------------------------------------- tokens

def _secret():
    key = str(SECRET_FILE)
    s = _secret_cache.get(key)
    if s is not None:
        return s
    if SECRET_FILE.exists():
        try:
            s = bytes.fromhex(SECRET_FILE.read_text(encoding="utf-8").strip())
        except (OSError, ValueError):
            s = b""
    else:
        s = b""
    if not s:
        s = secrets.token_bytes(32)
        SECRET_FILE.parent.mkdir(parents=True, exist_ok=True)
        SECRET_FILE.write_text(s.hex(), encoding="utf-8")
    _secret_cache[key] = s
    return s


def _b64e(raw):
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64d(txt):
    pad = "=" * (-len(txt) % 4)
    return base64.urlsafe_b64decode(txt + pad)


def _sign(payload_b64):
    return hmac.new(_secret(), payload_b64.encode("ascii"), hashlib.sha256).hexdigest()


def make_token(username, ttl=TOKEN_TTL):
    payload = _b64e(json.dumps({"u": username, "exp": int(time.time()) + int(ttl)},
                               separators=(",", ":")).encode("utf-8"))
    return payload + "." + _sign(payload)


def parse_token(token):
    """Username carried by a valid, unexpired token, else None."""
    if not token or "." not in token:
        return None
    payload, _, sig = token.rpartition(".")
    if not hmac.compare_digest(_sign(payload), sig):
        return None
    try:
        body = json.loads(_b64d(payload))
    except (ValueError, TypeError):
        return None
    if not isinstance(body, dict) or body.get("exp", 0) < time.time():
        return None
    return body.get("u")


def user_from_token(token):
    """Public user record for a token, or None (bad token or deleted user)."""
    username = parse_token(token)
    if not username:
        return None
    u = find(username)
    return public(u) if u else None
