"""Multi-worker Discord OAuth rate-limit cooldown and duplicate-callback guard.

Uses a lightweight local SQLite store (Python stdlib, zero paid dependencies,
no application database migrations) so multiple Gunicorn workers sharing a
container enforce cooldowns and single-use callback state claims atomically.

Never stores raw OAuth state values, authorization codes, tokens, or secrets.
"""

import hashlib
import math
import os
import sqlite3
import tempfile
import threading
import time

DEFAULT_COOLDOWN_SECONDS = 60
MAX_COOLDOWN_SECONDS = 86400
_STATE_CLAIM_MAX_TTL = 900

_MEMORY_LOCK = threading.Lock()


def _normalize_duration(retry_after):
    """Return an integer cooldown duration in seconds within safe bounds."""
    if (
        isinstance(retry_after, (int, float))
        and not isinstance(retry_after, bool)
        and math.isfinite(retry_after)
        and retry_after > 0
    ):
        return min(int(math.ceil(retry_after)), MAX_COOLDOWN_SECONDS)
    return DEFAULT_COOLDOWN_SECONDS


def _state_hash(state):
    return hashlib.sha256(str(state).encode("utf-8")).hexdigest()


def _store_path_for_app(app):
    """Return a shared local SQLite file path for multi-worker apps, or None for in-memory."""
    explicit = app.config.get("DISCORD_RATE_LIMIT_STORE_PATH")
    if isinstance(explicit, str) and explicit.strip():
        return explicit.strip()
    db_uri = str(app.config.get("SQLALCHEMY_DATABASE_URI") or "").strip()
    if not db_uri or db_uri in ("sqlite://", "sqlite:///:memory:"):
        return None
    digest = hashlib.sha256(db_uri.encode("utf-8")).hexdigest()[:16]
    return os.path.join(tempfile.gettempdir(), f"l2p_discord_oauth_guard_{digest}.sqlite3")


def _memory_store(app):
    store = app.extensions.get("discord_oauth_guard")
    if store is None:
        store = {"cooldowns": {}, "states": {}}
        app.extensions["discord_oauth_guard"] = store
    return store


def _open_db(path):
    conn = sqlite3.connect(path, timeout=2.0, isolation_level=None)
    conn.execute("PRAGMA busy_timeout = 2000")
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS discord_cooldowns (
            scope_key TEXT PRIMARY KEY,
            scope_type TEXT NOT NULL,
            expires_at REAL NOT NULL,
            recorded_at REAL NOT NULL
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS discord_consumed_states (
            state_hash TEXT PRIMARY KEY,
            expires_at REAL NOT NULL
        )
        """
    )
    return conn


def _prune_memory(store, now):
    for key in [k for k, v in store["cooldowns"].items() if v["expires_at"] <= now]:
        del store["cooldowns"][key]
    for key in [k for k, exp in store["states"].items() if exp <= now]:
        del store["states"][key]


def record_rate_limit(app, *, user_id, retry_after=None, shared_scope=False, now=None):
    """Record a rate-limit cooldown.

    Always records a cooldown for ``user_id``. Only records a ``global``
    cooldown (affecting all users) when ``shared_scope`` is True—i.e. when
    Discord response evidence positively confirms a global, shared, or
    upstream edge rate limit. Never blocks unrelated users when scope is unknown.

    Returns ``{"retry_after": int, "retry_at": int, "scope": "global" | "user"}``.
    """
    now_ts = float(time.time() if now is None else now)
    duration = _normalize_duration(retry_after)
    expires_at = now_ts + duration
    scope_type = "global" if shared_scope else "user"
    entries = [(f"user:{int(user_id)}", "user")]
    if shared_scope:
        entries.append(("global", "global"))

    path = _store_path_for_app(app)
    if path is not None:
        try:
            conn = _open_db(path)
            try:
                conn.execute("BEGIN IMMEDIATE")
                conn.execute("DELETE FROM discord_cooldowns WHERE expires_at <= ?", (now_ts,))
                for key, stype in entries:
                    conn.execute(
                        """
                        INSERT INTO discord_cooldowns (scope_key, scope_type, expires_at, recorded_at)
                        VALUES (?, ?, ?, ?)
                        ON CONFLICT(scope_key) DO UPDATE SET
                            scope_type = excluded.scope_type,
                            expires_at = MAX(discord_cooldowns.expires_at, excluded.expires_at),
                            recorded_at = excluded.recorded_at
                        """,
                        (key, stype, expires_at, now_ts),
                    )
                conn.execute("COMMIT")
            except Exception:
                try:
                    conn.execute("ROLLBACK")
                except Exception:
                    pass
                raise
            finally:
                conn.close()
            return {"retry_after": duration, "retry_at": int(math.ceil(expires_at)), "scope": scope_type}
        except sqlite3.Error:
            pass

    with _MEMORY_LOCK:
        store = _memory_store(app)
        _prune_memory(store, now_ts)
        for key, stype in entries:
            existing = store["cooldowns"].get(key)
            final_exp = max(existing["expires_at"], expires_at) if existing else expires_at
            store["cooldowns"][key] = {"scope_type": stype, "expires_at": final_exp, "recorded_at": now_ts}
    return {"retry_after": duration, "retry_at": int(math.ceil(expires_at)), "scope": scope_type}


def get_active_cooldown(app, *, user_id, now=None):
    """Return active cooldown info for ``user_id`` (or confirmed global cooldown), else None."""
    now_ts = float(time.time() if now is None else now)
    user_key = f"user:{int(user_id)}"
    rows = []

    path = _store_path_for_app(app)
    if path is not None:
        try:
            conn = _open_db(path)
            try:
                conn.execute("DELETE FROM discord_cooldowns WHERE expires_at <= ?", (now_ts,))
                rows = conn.execute(
                    "SELECT scope_type, expires_at FROM discord_cooldowns WHERE scope_key IN (?, 'global') AND expires_at > ?",
                    (user_key, now_ts),
                ).fetchall()
            finally:
                conn.close()
        except sqlite3.Error:
            rows = []
    else:
        with _MEMORY_LOCK:
            store = _memory_store(app)
            _prune_memory(store, now_ts)
            for key in (user_key, "global"):
                entry = store["cooldowns"].get(key)
                if entry and entry["expires_at"] > now_ts:
                    rows.append((entry["scope_type"], entry["expires_at"]))

    if not rows:
        return None

    best_scope, best_exp = max(rows, key=lambda item: item[1])
    remaining = max(1, int(math.ceil(best_exp - now_ts)))
    return {
        "active": True,
        "retry_after": remaining,
        "retry_at": int(math.ceil(best_exp)),
        "scope": best_scope,
    }


def claim_callback_state(app, state, expires_at=None, now=None):
    """Atomically claim a validated OAuth state across all workers.

    Returns True if this worker is the first to claim ``state`` and may
    proceed to token exchange; returns False if the same state was already
    claimed (preventing duplicate concurrent callback token exchanges).
    """
    if not isinstance(state, str) or not state:
        return False
    now_ts = float(time.time() if now is None else now)
    digest = _state_hash(state)
    ttl_exp = (
        float(expires_at)
        if isinstance(expires_at, (int, float)) and expires_at > now_ts
        else now_ts + _STATE_CLAIM_MAX_TTL
    )
    ttl_exp = min(ttl_exp, now_ts + _STATE_CLAIM_MAX_TTL)

    path = _store_path_for_app(app)
    if path is not None:
        try:
            conn = _open_db(path)
            try:
                conn.execute("BEGIN IMMEDIATE")
                conn.execute("DELETE FROM discord_consumed_states WHERE expires_at <= ?", (now_ts,))
                cursor = conn.execute(
                    "INSERT OR IGNORE INTO discord_consumed_states (state_hash, expires_at) VALUES (?, ?)",
                    (digest, ttl_exp),
                )
                claimed = cursor.rowcount == 1
                conn.execute("COMMIT")
                return claimed
            except Exception:
                try:
                    conn.execute("ROLLBACK")
                except Exception:
                    pass
                raise
            finally:
                conn.close()
        except sqlite3.Error:
            pass

    with _MEMORY_LOCK:
        store = _memory_store(app)
        _prune_memory(store, now_ts)
        if digest in store["states"]:
            return False
        store["states"][digest] = ttl_exp
        return True


def reset_guard(app):
    """Clear stored cooldown and consumed-state records (primarily for tests)."""
    path = _store_path_for_app(app)
    if path is not None and os.path.exists(path):
        try:
            conn = _open_db(path)
            try:
                conn.execute("DELETE FROM discord_cooldowns")
                conn.execute("DELETE FROM discord_consumed_states")
            finally:
                conn.close()
        except sqlite3.Error:
            pass
    with _MEMORY_LOCK:
        store = app.extensions.get("discord_oauth_guard")
        if store is not None:
            store["cooldowns"].clear()
            store["states"].clear()
