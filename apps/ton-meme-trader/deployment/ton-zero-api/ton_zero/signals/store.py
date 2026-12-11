"""Persistence for strategy signals, watchlists and scheduler runs.

The existing ``ton_zero.storage.Database`` exposes connections and transactions
but owns its schema, and this phase may not edit it. ``SignalStore`` therefore
creates its own tables plus its own version table (``strategy_schema``) on the
same SQLite file, idempotently and additively. Nothing in the base schema is
altered, so existing tables keep working untouched.
"""

from __future__ import annotations

import json
import sqlite3
from typing import Any

from ..storage import Database
from .models import expired_status

SCHEMA_VERSION = 1

DDL = """
CREATE TABLE IF NOT EXISTS strategy_signals (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    signal_id TEXT NOT NULL UNIQUE,
    dedupe_key TEXT NOT NULL UNIQUE,
    user_id TEXT NOT NULL,
    token_key TEXT NOT NULL,
    token_address TEXT NOT NULL,
    pair_address TEXT NOT NULL,
    strategy_name TEXT NOT NULL,
    strategy_version TEXT NOT NULL,
    direction TEXT NOT NULL CHECK(direction IN ('buy','sell')),
    confidence TEXT NOT NULL,
    risk_score INTEGER NOT NULL,
    source_timestamp INTEGER NOT NULL,
    generated_at INTEGER NOT NULL,
    expires_at INTEGER NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('ACTIVE','EXPIRED')),
    payload TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS strategy_signals_user
    ON strategy_signals(user_id, generated_at DESC);
CREATE INDEX IF NOT EXISTS strategy_signals_expiry
    ON strategy_signals(status, expires_at);
CREATE INDEX IF NOT EXISTS strategy_signals_token
    ON strategy_signals(token_key, generated_at DESC);

CREATE TABLE IF NOT EXISTS strategy_watchlist (
    user_id TEXT NOT NULL,
    token_key TEXT NOT NULL,
    token_address TEXT NOT NULL,
    pair_address TEXT,
    symbol TEXT,
    name TEXT,
    added_at INTEGER NOT NULL,
    PRIMARY KEY (user_id, token_key)
);
CREATE INDEX IF NOT EXISTS strategy_watchlist_user
    ON strategy_watchlist(user_id, added_at DESC);

CREATE TABLE IF NOT EXISTS strategy_scheduler_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at INTEGER NOT NULL,
    finished_at INTEGER NOT NULL,
    status TEXT NOT NULL,
    trigger TEXT,
    tokens_scanned INTEGER NOT NULL,
    tokens_ok INTEGER NOT NULL,
    tokens_failed INTEGER NOT NULL,
    signals_created INTEGER NOT NULL,
    signals_duplicate INTEGER NOT NULL,
    signals_expired INTEGER NOT NULL,
    errors TEXT NOT NULL,
    duration_ms INTEGER NOT NULL,
    next_run_at INTEGER
);
CREATE INDEX IF NOT EXISTS strategy_runs_time
    ON strategy_scheduler_runs(started_at DESC);
"""


def _statements(script: str) -> list[str]:
    statements: list[str] = []
    buffer: list[str] = []
    for line in script.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("--"):
            continue
        buffer.append(line)
        if stripped.endswith(";"):
            statements.append("\n".join(buffer).strip())
            buffer = []
    tail = "\n".join(buffer).strip()
    if tail:
        statements.append(tail)
    return statements


class SignalStore:
    def __init__(self, db: Database) -> None:
        self.db = db

    # ---------------------------------------------------------------- migration

    def migrate(self) -> int:
        with self.db.transaction() as connection:
            connection.execute(
                "CREATE TABLE IF NOT EXISTS strategy_schema "
                "(version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL)"
            )
            row = connection.execute(
                "SELECT MAX(version) AS version FROM strategy_schema"
            ).fetchone()
            current = int(row["version"] or 0)
            if current < SCHEMA_VERSION:
                for statement in _statements(DDL):
                    connection.execute(statement)
                connection.execute(
                    "INSERT INTO strategy_schema(version, applied_at) VALUES(?, datetime('now'))",
                    (SCHEMA_VERSION,),
                )
                current = SCHEMA_VERSION
        return current

    def schema_version(self) -> int:
        with self.db.reader() as connection:
            table = connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='strategy_schema'"
            ).fetchone()
            if not table:
                return 0
            row = connection.execute(
                "SELECT MAX(version) AS version FROM strategy_schema"
            ).fetchone()
        return int(row["version"] or 0)

    # ------------------------------------------------------------------ signals

    def insert_signal(
        self,
        *,
        signal_id: str,
        dedupe_key: str,
        user_id: str,
        token_key: str,
        token_address: str,
        pair_address: str,
        strategy_name: str,
        strategy_version: str,
        direction: str,
        confidence: str,
        risk_score: int,
        source_timestamp: int,
        generated_at: int,
        expires_at: int,
        payload: dict[str, Any],
    ) -> bool:
        """Insert one signal. Returns False when the dedupe key already exists."""
        with self.db.transaction() as connection:
            cursor = connection.execute(
                """INSERT OR IGNORE INTO strategy_signals(
                       signal_id, dedupe_key, user_id, token_key, token_address, pair_address,
                       strategy_name, strategy_version, direction, confidence, risk_score,
                       source_timestamp, generated_at, expires_at, status, payload)
                   VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'ACTIVE', ?)""",
                (
                    signal_id,
                    dedupe_key,
                    user_id,
                    token_key,
                    token_address,
                    pair_address,
                    strategy_name,
                    strategy_version,
                    direction,
                    confidence,
                    int(risk_score),
                    int(source_timestamp),
                    int(generated_at),
                    int(expires_at),
                    json.dumps(payload, ensure_ascii=False),
                ),
            )
            return int(cursor.rowcount or 0) > 0

    def list_signals(
        self,
        user_id: str,
        *,
        now: int,
        limit: int = 50,
        token_key: str | None = None,
        status: str | None = None,
    ) -> list[dict[str, Any]]:
        query = "SELECT * FROM strategy_signals WHERE user_id = ?"
        params: list[Any] = [user_id]
        if token_key:
            query += " AND token_key = ?"
            params.append(token_key)
        query += " ORDER BY generated_at DESC, id DESC LIMIT ?"
        params.append(max(1, min(int(limit), 200)))
        with self.db.reader() as connection:
            rows = connection.execute(query, params).fetchall()

        items = [expired_status(json.loads(row["payload"]), now) for row in rows]
        if status:
            wanted = status.strip().upper()
            items = [item for item in items if str(item.get("status")).upper() == wanted]
        return items

    def get_signal(self, user_id: str, signal_id: str, *, now: int) -> dict[str, Any] | None:
        with self.db.reader() as connection:
            row = connection.execute(
                "SELECT payload FROM strategy_signals WHERE user_id = ? AND signal_id = ?",
                (user_id, signal_id),
            ).fetchone()
        if row is None:
            return None
        return expired_status(json.loads(row["payload"]), now)

    def expire_signals(self, now: int) -> int:
        with self.db.transaction() as connection:
            cursor = connection.execute(
                "UPDATE strategy_signals SET status = 'EXPIRED' "
                "WHERE status = 'ACTIVE' AND expires_at <= ?",
                (int(now),),
            )
            return int(cursor.rowcount or 0)

    def count_signals(self, user_id: str) -> int:
        with self.db.reader() as connection:
            row = connection.execute(
                "SELECT COUNT(*) AS total FROM strategy_signals WHERE user_id = ?", (user_id,)
            ).fetchone()
        return int(row["total"] or 0)

    # ---------------------------------------------------------------- watchlist

    def watchlist_add(
        self,
        *,
        user_id: str,
        token_key: str,
        token_address: str,
        pair_address: str | None,
        symbol: str | None,
        name: str | None,
        now: int,
    ) -> tuple[dict[str, Any], bool]:
        with self.db.transaction() as connection:
            cursor = connection.execute(
                """INSERT OR IGNORE INTO strategy_watchlist(
                       user_id, token_key, token_address, pair_address, symbol, name, added_at)
                   VALUES(?, ?, ?, ?, ?, ?, ?)""",
                (user_id, token_key, token_address, pair_address, symbol, name, int(now)),
            )
            created = int(cursor.rowcount or 0) > 0
            row = connection.execute(
                "SELECT * FROM strategy_watchlist WHERE user_id = ? AND token_key = ?",
                (user_id, token_key),
            ).fetchone()
        return (_watchlist_json(row), created)

    def watchlist_get(self, user_id: str, token_key: str) -> dict[str, Any] | None:
        with self.db.reader() as connection:
            row = connection.execute(
                "SELECT * FROM strategy_watchlist WHERE user_id = ? AND token_key = ?",
                (user_id, token_key),
            ).fetchone()
        return _watchlist_json(row) if row is not None else None

    def watchlist_list(self, user_id: str) -> list[dict[str, Any]]:
        with self.db.reader() as connection:
            rows = connection.execute(
                "SELECT * FROM strategy_watchlist WHERE user_id = ? ORDER BY added_at DESC",
                (user_id,),
            ).fetchall()
        return [_watchlist_json(row) for row in rows]

    def watchlist_count(self, user_id: str) -> int:
        with self.db.reader() as connection:
            row = connection.execute(
                "SELECT COUNT(*) AS total FROM strategy_watchlist WHERE user_id = ?", (user_id,)
            ).fetchone()
        return int(row["total"] or 0)

    def watchlist_remove(self, user_id: str, token_key: str) -> bool:
        with self.db.transaction() as connection:
            cursor = connection.execute(
                "DELETE FROM strategy_watchlist WHERE user_id = ? AND token_key = ?",
                (user_id, token_key),
            )
            return int(cursor.rowcount or 0) > 0

    def watchlist_tokens(self, limit: int = 25) -> list[dict[str, Any]]:
        """Distinct watched tokens with the users watching each one.

        Provider calls are per token, so the scheduler scans tokens once and
        generates a separate, user-scoped signal for every watcher.
        """
        with self.db.reader() as connection:
            rows = connection.execute(
                """SELECT token_key,
                          MIN(token_address) AS token_address,
                          MIN(symbol) AS symbol,
                          MIN(added_at) AS first_added_at,
                          GROUP_CONCAT(user_id) AS users
                   FROM strategy_watchlist
                   GROUP BY token_key
                   ORDER BY first_added_at ASC
                   LIMIT ?""",
                (max(1, min(int(limit), 500)),),
            ).fetchall()
        tokens = []
        for row in rows:
            users = [item for item in str(row["users"] or "").split(",") if item]
            tokens.append(
                {
                    "token_key": row["token_key"],
                    "token_address": row["token_address"],
                    "symbol": row["symbol"],
                    "users": users,
                }
            )
        return tokens

    # ------------------------------------------------------------------- runs

    def record_run(self, summary: dict[str, Any]) -> int:
        with self.db.transaction() as connection:
            cursor = connection.execute(
                """INSERT INTO strategy_scheduler_runs(
                       started_at, finished_at, status, trigger, tokens_scanned, tokens_ok,
                       tokens_failed, signals_created, signals_duplicate, signals_expired,
                       errors, duration_ms, next_run_at)
                   VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    int(summary["started_at"]),
                    int(summary["finished_at"]),
                    str(summary["status"]),
                    str(summary.get("trigger") or "timer"),
                    int(summary.get("tokens_scanned", 0)),
                    int(summary.get("tokens_ok", 0)),
                    int(summary.get("tokens_failed", 0)),
                    int(summary.get("signals_created", 0)),
                    int(summary.get("signals_duplicate", 0)),
                    int(summary.get("signals_expired", 0)),
                    json.dumps(summary.get("errors") or [], ensure_ascii=False)[:8000],
                    int(summary.get("duration_ms", 0)),
                    None if summary.get("next_run_at") is None else int(summary["next_run_at"]),
                ),
            )
            return int(cursor.lastrowid)

    def last_run(self) -> dict[str, Any] | None:
        with self.db.reader() as connection:
            row = connection.execute(
                "SELECT * FROM strategy_scheduler_runs ORDER BY id DESC LIMIT 1"
            ).fetchone()
        return _run_json(row) if row is not None else None

    def runs(self, limit: int = 10) -> list[dict[str, Any]]:
        with self.db.reader() as connection:
            rows = connection.execute(
                "SELECT * FROM strategy_scheduler_runs ORDER BY id DESC LIMIT ?",
                (max(1, min(int(limit), 100)),),
            ).fetchall()
        return [_run_json(row) for row in rows]


def _watchlist_json(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "token_address": row["token_address"],
        "token_key": row["token_key"],
        "pair_address": row["pair_address"],
        "symbol": row["symbol"],
        "name": row["name"],
        "added_at": row["added_at"],
    }


def _run_json(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "started_at": row["started_at"],
        "finished_at": row["finished_at"],
        "status": row["status"],
        "trigger": row["trigger"],
        "tokens_scanned": row["tokens_scanned"],
        "tokens_ok": row["tokens_ok"],
        "tokens_failed": row["tokens_failed"],
        "signals_created": row["signals_created"],
        "signals_duplicate": row["signals_duplicate"],
        "signals_expired": row["signals_expired"],
        "errors": json.loads(row["errors"] or "[]"),
        "duration_ms": row["duration_ms"],
        "next_run_at": row["next_run_at"],
    }
