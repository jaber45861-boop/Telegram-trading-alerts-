"""SQLite persistence with ordered, in-code migrations.

Money columns are TEXT and always hold Decimal string form. Rows are scoped by
``user_id`` and every query that touches paper data filters on it, so one user
can never read or mutate another user's portfolio.
"""

from __future__ import annotations

import contextlib
import json
import sqlite3
from pathlib import Path
from typing import Any, Iterator

#: Revoked rows are unusable; keep them briefly for forensics, then drop them.
REVOKED_SESSION_RETENTION_SECONDS = 7 * 24 * 60 * 60

MIGRATION_1 = """
CREATE TABLE IF NOT EXISTS accounts (
    user_id TEXT PRIMARY KEY,
    cash TEXT NOT NULL,
    start_balance TEXT NOT NULL,
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS positions (
    user_id TEXT NOT NULL,
    token_key TEXT NOT NULL,
    token_address TEXT NOT NULL,
    symbol TEXT NOT NULL,
    quantity TEXT NOT NULL,
    cost_basis TEXT NOT NULL,
    first_opened_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL,
    PRIMARY KEY (user_id, token_key)
);

CREATE TABLE IF NOT EXISTS orders (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id TEXT NOT NULL,
    order_key TEXT,
    mode TEXT NOT NULL CHECK(mode = 'paper'),
    side TEXT NOT NULL CHECK(side IN ('buy','sell')),
    token_address TEXT NOT NULL,
    token_key TEXT NOT NULL,
    symbol TEXT NOT NULL,
    quantity TEXT NOT NULL,
    price_usd TEXT NOT NULL,
    reference_price_usd TEXT NOT NULL,
    notional_usd TEXT NOT NULL,
    fee_usd TEXT NOT NULL,
    cash_delta_usd TEXT NOT NULL,
    realized_pnl_usd TEXT,
    slippage_bps INTEGER NOT NULL,
    fee_bps INTEGER NOT NULL,
    strategy_id TEXT,
    signal_id TEXT,
    data_observed_at INTEGER NOT NULL,
    created_at INTEGER NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS orders_user_key
    ON orders(user_id, order_key) WHERE order_key IS NOT NULL;
CREATE INDEX IF NOT EXISTS orders_user_time ON orders(user_id, created_at DESC);

CREATE TABLE IF NOT EXISTS analyses (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id TEXT NOT NULL,
    token_key TEXT NOT NULL,
    token_address TEXT NOT NULL,
    symbol TEXT NOT NULL,
    score INTEGER NOT NULL,
    status TEXT NOT NULL,
    confidence TEXT NOT NULL,
    observed_at INTEGER NOT NULL,
    payload TEXT NOT NULL,
    created_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS analyses_user_time ON analyses(user_id, created_at DESC);

CREATE TABLE IF NOT EXISTS audit_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at INTEGER NOT NULL,
    actor TEXT NOT NULL,
    action TEXT NOT NULL,
    outcome TEXT NOT NULL,
    target TEXT,
    detail TEXT
);
CREATE INDEX IF NOT EXISTS audit_actor_time ON audit_log(actor, created_at DESC);
"""

#: Additive identity tables. Trading tables above are never dropped or
#: rewritten: every statement here is ``CREATE ... IF NOT EXISTS`` so applying
#: it to a database that already holds accounts and paper orders is safe.
MIGRATION_2 = """
CREATE TABLE IF NOT EXISTS users (
    user_id TEXT PRIMARY KEY,
    email TEXT NOT NULL,
    email_normalized TEXT NOT NULL UNIQUE,
    password_hash TEXT,
    display_name TEXT,
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS sessions (
    session_id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
    token_hash TEXT NOT NULL UNIQUE,
    csrf_hash TEXT NOT NULL,
    source TEXT NOT NULL,
    created_at INTEGER NOT NULL,
    expires_at INTEGER NOT NULL,
    last_seen_at INTEGER NOT NULL,
    revoked_at INTEGER
);
CREATE INDEX IF NOT EXISTS sessions_user ON sessions(user_id, expires_at DESC);
CREATE INDEX IF NOT EXISTS sessions_expiry ON sessions(expires_at);

CREATE TABLE IF NOT EXISTS oauth_identities (
    provider TEXT NOT NULL,
    subject TEXT NOT NULL,
    user_id TEXT NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
    email TEXT,
    created_at INTEGER NOT NULL,
    last_login_at INTEGER NOT NULL,
    PRIMARY KEY (provider, subject)
);
CREATE UNIQUE INDEX IF NOT EXISTS oauth_identity_user
    ON oauth_identities(user_id, provider);

CREATE TABLE IF NOT EXISTS login_attempts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    bucket TEXT NOT NULL,
    attempted_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS login_attempts_bucket
    ON login_attempts(bucket, attempted_at DESC);
"""

MIGRATIONS: tuple[tuple[int, str], ...] = ((1, MIGRATION_1), (2, MIGRATION_2))

SCHEMA_VERSION = MIGRATIONS[-1][0]


class Database:
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        if str(self.path) != ":memory:":
            self.path.parent.mkdir(parents=True, exist_ok=True)

    # ------------------------------------------------------------ connections

    def connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(str(self.path), timeout=20, isolation_level=None)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA busy_timeout = 5000")
        if str(self.path) != ":memory:":
            connection.execute("PRAGMA journal_mode = WAL")
        return connection

    @contextlib.contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        connection = self.connect()
        try:
            connection.execute("BEGIN IMMEDIATE")
            yield connection
            connection.execute("COMMIT")
        except Exception:
            with contextlib.suppress(sqlite3.Error):
                connection.execute("ROLLBACK")
            raise
        finally:
            connection.close()

    @contextlib.contextmanager
    def reader(self) -> Iterator[sqlite3.Connection]:
        connection = self.connect()
        try:
            yield connection
        finally:
            connection.close()

    # -------------------------------------------------------------- migrations

    def migrate(self) -> int:
        with self.transaction() as connection:
            connection.execute(
                "CREATE TABLE IF NOT EXISTS schema_version (version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL)"
            )
            row = connection.execute("SELECT MAX(version) AS version FROM schema_version").fetchone()
            current = int(row["version"] or 0)
            for version, script in MIGRATIONS:
                if version <= current:
                    continue
                for statement in _split_sql(script):
                    connection.execute(statement)
                connection.execute(
                    "INSERT INTO schema_version(version, applied_at) VALUES(?, datetime('now'))",
                    (version,),
                )
                current = version
        return current

    def current_version(self) -> int:
        with self.reader() as connection:
            table = connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='schema_version'"
            ).fetchone()
            if not table:
                return 0
            row = connection.execute("SELECT MAX(version) AS version FROM schema_version").fetchone()
        return int(row["version"] or 0)

    def healthy(self) -> bool:
        try:
            with self.reader() as connection:
                connection.execute("SELECT 1").fetchone()
        except sqlite3.Error:
            return False
        return True

    # ---------------------------------------------------------------- accounts

    def ensure_account(self, user_id: str, start_balance: str, now: int) -> sqlite3.Row:
        with self.transaction() as connection:
            connection.execute(
                """INSERT OR IGNORE INTO accounts(user_id, cash, start_balance, created_at, updated_at)
                   VALUES(?, ?, ?, ?, ?)""",
                (user_id, start_balance, start_balance, now, now),
            )
            row = connection.execute("SELECT * FROM accounts WHERE user_id = ?", (user_id,)).fetchone()
        return row

    def get_account(self, user_id: str) -> sqlite3.Row | None:
        with self.reader() as connection:
            return connection.execute("SELECT * FROM accounts WHERE user_id = ?", (user_id,)).fetchone()

    # --------------------------------------------------------------- positions

    def list_positions(self, user_id: str) -> list[sqlite3.Row]:
        with self.reader() as connection:
            return connection.execute(
                "SELECT * FROM positions WHERE user_id = ? ORDER BY updated_at DESC", (user_id,)
            ).fetchall()

    def get_position(self, connection: sqlite3.Connection, user_id: str, token_key: str) -> sqlite3.Row | None:
        return connection.execute(
            "SELECT * FROM positions WHERE user_id = ? AND token_key = ?", (user_id, token_key)
        ).fetchone()

    def count_positions(self, connection: sqlite3.Connection, user_id: str) -> int:
        row = connection.execute(
            "SELECT COUNT(*) AS total FROM positions WHERE user_id = ?", (user_id,)
        ).fetchone()
        return int(row["total"] or 0)

    def total_cost_basis(self, connection: sqlite3.Connection, user_id: str) -> str:
        rows = connection.execute(
            "SELECT cost_basis FROM positions WHERE user_id = ?", (user_id,)
        ).fetchall()
        from .money import ZERO, dec

        return str(sum((dec(row["cost_basis"]) for row in rows), ZERO))

    def upsert_position(self, connection: sqlite3.Connection, user_id: str, position: dict[str, Any]) -> None:
        connection.execute(
            """INSERT INTO positions(user_id, token_key, token_address, symbol, quantity, cost_basis,
                                     first_opened_at, updated_at)
               VALUES(:user_id, :token_key, :token_address, :symbol, :quantity, :cost_basis,
                      :first_opened_at, :updated_at)
               ON CONFLICT(user_id, token_key) DO UPDATE SET
                   quantity = excluded.quantity,
                   cost_basis = excluded.cost_basis,
                   symbol = excluded.symbol,
                   token_address = excluded.token_address,
                   updated_at = excluded.updated_at""",
            {"user_id": user_id, **position},
        )

    def delete_position(self, connection: sqlite3.Connection, user_id: str, token_key: str) -> None:
        connection.execute(
            "DELETE FROM positions WHERE user_id = ? AND token_key = ?", (user_id, token_key)
        )

    # ------------------------------------------------------------------ orders

    def insert_order(self, connection: sqlite3.Connection, order: dict[str, Any]) -> int:
        cursor = connection.execute(
            """INSERT INTO orders(user_id, order_key, mode, side, token_address, token_key, symbol,
                                  quantity, price_usd, reference_price_usd, notional_usd, fee_usd,
                                  cash_delta_usd, realized_pnl_usd, slippage_bps, fee_bps,
                                  strategy_id, signal_id, data_observed_at, created_at)
               VALUES(:user_id, :order_key, 'paper', :side, :token_address, :token_key, :symbol,
                      :quantity, :price_usd, :reference_price_usd, :notional_usd, :fee_usd,
                      :cash_delta_usd, :realized_pnl_usd, :slippage_bps, :fee_bps,
                      :strategy_id, :signal_id, :data_observed_at, :created_at)""",
            order,
        )
        return int(cursor.lastrowid)

    def find_order_by_key(self, connection: sqlite3.Connection, user_id: str,
                          order_key: str) -> sqlite3.Row | None:
        return connection.execute(
            "SELECT * FROM orders WHERE user_id = ? AND order_key = ?", (user_id, order_key)
        ).fetchone()

    def list_orders(self, user_id: str, limit: int = 50) -> list[sqlite3.Row]:
        with self.reader() as connection:
            return connection.execute(
                "SELECT * FROM orders WHERE user_id = ? ORDER BY id DESC LIMIT ?",
                (user_id, max(1, min(limit, 200))),
            ).fetchall()

    def realized_pnl_since(self, connection: sqlite3.Connection, user_id: str, since: int) -> str:
        from .money import ZERO, dec

        rows = connection.execute(
            """SELECT realized_pnl_usd FROM orders
               WHERE user_id = ? AND realized_pnl_usd IS NOT NULL AND created_at >= ?""",
            (user_id, since),
        ).fetchall()
        return str(sum((dec(row["realized_pnl_usd"]) for row in rows), ZERO))

    def recent_closed_orders(self, connection: sqlite3.Connection, user_id: str,
                             limit: int = 20) -> list[sqlite3.Row]:
        return connection.execute(
            """SELECT realized_pnl_usd, created_at FROM orders
               WHERE user_id = ? AND side = 'sell' AND realized_pnl_usd IS NOT NULL
               ORDER BY id DESC LIMIT ?""",
            (user_id, limit),
        ).fetchall()

    def realized_pnl_total(self, user_id: str) -> str:
        from .money import ZERO, dec

        with self.reader() as connection:
            rows = connection.execute(
                "SELECT realized_pnl_usd FROM orders WHERE user_id = ? AND realized_pnl_usd IS NOT NULL",
                (user_id,),
            ).fetchall()
        return str(sum((dec(row["realized_pnl_usd"]) for row in rows), ZERO))

    # --------------------------------------------------------------- analyses

    def insert_analysis(self, record: dict[str, Any]) -> int:
        with self.transaction() as connection:
            cursor = connection.execute(
                """INSERT INTO analyses(user_id, token_key, token_address, symbol, score, status,
                                        confidence, observed_at, payload, created_at)
                   VALUES(:user_id, :token_key, :token_address, :symbol, :score, :status,
                          :confidence, :observed_at, :payload, :created_at)""",
                {**record, "payload": json.dumps(record["payload"], ensure_ascii=False)},
            )
            return int(cursor.lastrowid)

    def list_analyses(self, user_id: str, limit: int = 20) -> list[dict[str, Any]]:
        with self.reader() as connection:
            rows = connection.execute(
                """SELECT * FROM analyses WHERE user_id = ? ORDER BY id DESC LIMIT ?""",
                (user_id, max(1, min(limit, 100))),
            ).fetchall()
        return [
            {
                "id": row["id"],
                "token_address": row["token_address"],
                "token_key": row["token_key"],
                "symbol": row["symbol"],
                "score": row["score"],
                "status": row["status"],
                "confidence": row["confidence"],
                "observed_at": row["observed_at"],
                "created_at": row["created_at"],
            }
            for row in rows
        ]

    # ------------------------------------------------------------------- audit

    def audit(self, *, actor: str, action: str, outcome: str, target: str | None = None,
              detail: dict[str, Any] | None = None, now: int | None = None) -> None:
        import time

        with self.transaction() as connection:
            connection.execute(
                """INSERT INTO audit_log(created_at, actor, action, outcome, target, detail)
                   VALUES(?, ?, ?, ?, ?, ?)""",
                (
                    int(now if now is not None else time.time()),
                    actor,
                    action,
                    outcome,
                    target,
                    json.dumps(detail or {}, ensure_ascii=False)[:4000],
                ),
            )

    def list_audit(self, actor: str | None, limit: int = 50) -> list[dict[str, Any]]:
        query = "SELECT * FROM audit_log"
        params: list[Any] = []
        if actor:
            query += " WHERE actor = ?"
            params.append(actor)
        query += " ORDER BY id DESC LIMIT ?"
        params.append(max(1, min(limit, 200)))
        with self.reader() as connection:
            rows = connection.execute(query, params).fetchall()
        return [
            {
                "id": row["id"],
                "created_at": row["created_at"],
                "actor": row["actor"],
                "action": row["action"],
                "outcome": row["outcome"],
                "target": row["target"],
                "detail": json.loads(row["detail"] or "{}"),
            }
            for row in rows
        ]


    # ------------------------------------------------------------------- users

    def create_user(
        self,
        *,
        user_id: str,
        email: str,
        email_normalized: str,
        password_hash: str | None,
        now: int,
        display_name: str | None = None,
    ) -> None:
        """Insert a user. ``email_normalized`` is UNIQUE, so duplicates raise
        :class:`sqlite3.IntegrityError` and callers map that to 409."""
        with self.transaction() as connection:
            connection.execute(
                """INSERT INTO users(user_id, email, email_normalized, password_hash,
                                     display_name, created_at, updated_at)
                   VALUES(?, ?, ?, ?, ?, ?, ?)""",
                (user_id, email, email_normalized, password_hash, display_name, now, now),
            )

    def ensure_user_stub(self, user_id: str, now: int) -> None:
        """Make sure a user row exists for a session minted outside a signup.

        Used by tests and by operator-created accounts; the address is clearly
        non-routable so it can never collide with a real registration.
        """
        with self.transaction() as connection:
            connection.execute(
                """INSERT OR IGNORE INTO users(user_id, email, email_normalized, password_hash,
                                              display_name, created_at, updated_at)
                   VALUES(?, ?, ?, NULL, NULL, ?, ?)""",
                (user_id, f"{user_id}@session.invalid", f"{user_id}@session.invalid", now, now),
            )

    def get_user(self, user_id: str) -> sqlite3.Row | None:
        with self.reader() as connection:
            return connection.execute(
                "SELECT * FROM users WHERE user_id = ?", (user_id,)
            ).fetchone()

    def find_user_by_email(self, email_normalized: str) -> sqlite3.Row | None:
        with self.reader() as connection:
            return connection.execute(
                "SELECT * FROM users WHERE email_normalized = ?", (email_normalized,)
            ).fetchone()

    def set_password_hash(self, user_id: str, password_hash: str, now: int) -> None:
        with self.transaction() as connection:
            connection.execute(
                "UPDATE users SET password_hash = ?, updated_at = ? WHERE user_id = ?",
                (password_hash, now, user_id),
            )

    # ---------------------------------------------------------------- sessions

    def create_session(
        self,
        *,
        session_id: str,
        user_id: str,
        token_hash: str,
        csrf_hash: str,
        source: str,
        created_at: int,
        expires_at: int,
    ) -> None:
        with self.transaction() as connection:
            connection.execute(
                """INSERT INTO sessions(session_id, user_id, token_hash, csrf_hash, source,
                                         created_at, expires_at, last_seen_at, revoked_at)
                   VALUES(?, ?, ?, ?, ?, ?, ?, ?, NULL)""",
                (session_id, user_id, token_hash, csrf_hash, source,
                 created_at, expires_at, created_at),
            )

    def find_session(self, token_hash: str) -> sqlite3.Row | None:
        with self.reader() as connection:
            return connection.execute(
                "SELECT * FROM sessions WHERE token_hash = ?", (token_hash,)
            ).fetchone()

    def set_csrf_hash(self, session_id: str, csrf_hash: str) -> None:
        with self.transaction() as connection:
            connection.execute(
                "UPDATE sessions SET csrf_hash = ? WHERE session_id = ?",
                (csrf_hash, session_id),
            )

    def touch_session(self, session_id: str, now: int) -> None:
        with self.transaction() as connection:
            connection.execute(
                "UPDATE sessions SET last_seen_at = ? WHERE session_id = ?", (now, session_id)
            )

    def revoke_session(self, session_id: str, now: int) -> None:
        with self.transaction() as connection:
            connection.execute(
                "UPDATE sessions SET revoked_at = ? WHERE session_id = ? AND revoked_at IS NULL",
                (now, session_id),
            )

    def revoke_user_sessions(self, user_id: str, now: int) -> int:
        with self.transaction() as connection:
            cursor = connection.execute(
                """UPDATE sessions SET revoked_at = ?
                   WHERE user_id = ? AND revoked_at IS NULL""",
                (now, user_id),
            )
            return int(cursor.rowcount or 0)

    def purge_expired_sessions(self, now: int) -> int:
        with self.transaction() as connection:
            cursor = connection.execute(
                "DELETE FROM sessions WHERE expires_at <= ?",
                (now,),
            )
            return int(cursor.rowcount or 0)

    def purge_stale_sessions(
        self,
        now: int,
        *,
        revoked_retention_seconds: int = REVOKED_SESSION_RETENTION_SECONDS,
    ) -> int:
        """Delete sessions that can never authenticate again.

        Expired rows go immediately; revoked rows are kept for a short forensic
        window and then removed. A valid session (not revoked, not expired)
        never matches, and repeated runs are harmless.
        """
        cutoff = int(now) - max(0, int(revoked_retention_seconds))
        with self.transaction() as connection:
            cursor = connection.execute(
                """DELETE FROM sessions
                   WHERE expires_at <= ?
                      OR (revoked_at IS NOT NULL AND revoked_at <= ?)""",
                (int(now), cutoff),
            )
            return int(cursor.rowcount or 0)

    # --------------------------------------------------------- oauth identities

    def insert_oauth_identity(
        self,
        *,
        provider: str,
        subject: str,
        user_id: str,
        email: str,
        now: int,
    ) -> None:
        with self.transaction() as connection:
            connection.execute(
                """INSERT INTO oauth_identities(provider, subject, user_id, email,
                                                 created_at, last_login_at)
                   VALUES(?, ?, ?, ?, ?, ?)""",
                (provider, subject, user_id, email, now, now),
            )

    def find_oauth_identity(self, provider: str, subject: str) -> sqlite3.Row | None:
        with self.reader() as connection:
            return connection.execute(
                "SELECT * FROM oauth_identities WHERE provider = ? AND subject = ?",
                (provider, subject),
            ).fetchone()

    def find_oauth_identity_for_user(self, provider: str, user_id: str) -> sqlite3.Row | None:
        with self.reader() as connection:
            return connection.execute(
                "SELECT * FROM oauth_identities WHERE provider = ? AND user_id = ?",
                (provider, user_id),
            ).fetchone()

    def touch_oauth_identity(self, provider: str, subject: str, email: str, now: int) -> None:
        with self.transaction() as connection:
            connection.execute(
                """UPDATE oauth_identities SET last_login_at = ?, email = ?
                   WHERE provider = ? AND subject = ?""",
                (now, email, provider, subject),
            )

    # ---------------------------------------------------------- login attempts

    def record_login_attempt(self, bucket: str, now: int) -> None:
        with self.transaction() as connection:
            connection.execute(
                "INSERT INTO login_attempts(bucket, attempted_at) VALUES(?, ?)", (bucket, now)
            )

    def count_login_attempts(self, bucket: str, since: int) -> int:
        with self.reader() as connection:
            row = connection.execute(
                """SELECT COUNT(*) AS total FROM login_attempts
                   WHERE bucket = ? AND attempted_at >= ?""",
                (bucket, since),
            ).fetchone()
        return int(row["total"] or 0)

    def clear_login_attempts(self, bucket: str) -> None:
        with self.transaction() as connection:
            connection.execute("DELETE FROM login_attempts WHERE bucket = ?", (bucket,))

    def prune_login_attempts(self, before: int) -> None:
        with self.transaction() as connection:
            connection.execute("DELETE FROM login_attempts WHERE attempted_at < ?", (before,))


def _split_sql(script: str) -> list[str]:
    """Split a migration script on ``;`` at end of line (no stored procedures here)."""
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
