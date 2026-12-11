from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
import aiosqlite
from app.models import Asset, AssetState

SCHEMA_SQL = """
PRAGMA journal_mode = WAL;
PRAGMA synchronous = NORMAL;
PRAGMA foreign_keys = ON;
PRAGMA busy_timeout = 10000;

CREATE TABLE IF NOT EXISTS assets (
    id TEXT PRIMARY KEY,
    seq_no INTEGER NOT NULL DEFAULT 0,
    course TEXT NOT NULL,
    subject TEXT NOT NULL DEFAULT '',
    title TEXT NOT NULL,
    date TEXT NOT NULL DEFAULT '',
    url TEXT NOT NULL,
    type TEXT NOT NULL DEFAULT 'UNKNOWN',
    key TEXT NOT NULL,
    state TEXT NOT NULL DEFAULT 'pending',
    attempts INTEGER NOT NULL DEFAULT 0,
    file_path TEXT,
    tg_msg_id INTEGER,
    error TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_assets_key ON assets(key);
CREATE INDEX IF NOT EXISTS idx_assets_state ON assets(state);
CREATE INDEX IF NOT EXISTS idx_assets_seq ON assets(seq_no);

CREATE TABLE IF NOT EXISTS bot_settings (
    k TEXT PRIMARY KEY,
    v TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS admins (
    user_id INTEGER PRIMARY KEY,
    added_by INTEGER NOT NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
"""


class Database:
    """Async SQLite manager for queue, settings, and admin access control."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)

    @asynccontextmanager
    async def connect(self) -> AsyncIterator[aiosqlite.Connection]:
        conn = await aiosqlite.connect(str(self.db_path))
        conn.row_factory = aiosqlite.Row
        try:
            yield conn
        finally:
            await conn.close()

    async def init_schema(self, owner_id: int, initial_admins: list[int], default_channel: int | None, default_footer: str) -> None:
        async with self.connect() as conn:
            await conn.executescript(SCHEMA_SQL)
            await conn.execute(
                "UPDATE assets SET state = ? WHERE state IN (?, ?)",
                (AssetState.PENDING.value, AssetState.DOWNLOADING.value, AssetState.UPLOADING.value),
            )
            await conn.execute(
                "INSERT OR IGNORE INTO admins (user_id, added_by) VALUES (?, ?)",
                (owner_id, owner_id),
            )
            for adm in initial_admins:
                await conn.execute(
                    "INSERT OR IGNORE INTO admins (user_id, added_by) VALUES (?, ?)",
                    (adm, owner_id),
                )
            if default_channel is not None:
                await conn.execute(
                    "INSERT OR IGNORE INTO bot_settings (k, v) VALUES ('target_channel_id', ?)",
                    (str(default_channel),),
                )
            await conn.execute(
                "INSERT OR IGNORE INTO bot_settings (k, v) VALUES ('footer', ?)",
                (default_footer,),
            )
            await conn.execute(
                "INSERT OR IGNORE INTO bot_settings (k, v) VALUES ('is_paused', '0')"
            )
            await conn.commit()

    async def get_setting(self, key: str, default: str | None = None) -> str | None:
        async with self.connect() as conn:
            cur = await conn.execute("SELECT v FROM bot_settings WHERE k = ?", (key,))
            row = await cur.fetchone()
            return row["v"] if row else default

    async def set_setting(self, key: str, value: str | None) -> None:
        async with self.connect() as conn:
            if value is None:
                await conn.execute("DELETE FROM bot_settings WHERE k = ?", (key,))
            else:
                await conn.execute(
                    "INSERT INTO bot_settings (k, v) VALUES (?, ?) ON CONFLICT(k) DO UPDATE SET v = excluded.v",
                    (key, value),
                )
            await conn.commit()

    async def is_authorized(self, user_id: int, owner_id: int) -> bool:
        if user_id == owner_id:
            return True
        async with self.connect() as conn:
            cur = await conn.execute("SELECT 1 FROM admins WHERE user_id = ?", (user_id,))
            row = await cur.fetchone()
            return row is not None

    async def add_admin(self, user_id: int, added_by: int) -> bool:
        async with self.connect() as conn:
            cur = await conn.execute(
                "INSERT OR IGNORE INTO admins (user_id, added_by) VALUES (?, ?)",
                (user_id, added_by),
            )
            await conn.commit()
            return cur.rowcount > 0

    async def remove_admin(self, user_id: int, owner_id: int) -> bool:
        if user_id == owner_id:
            return False
        async with self.connect() as conn:
            cur = await conn.execute("DELETE FROM admins WHERE user_id = ?", (user_id,))
            await conn.commit()
            return cur.rowcount > 0

    async def list_admins(self) -> list[int]:
        async with self.connect() as conn:
            cur = await conn.execute("SELECT user_id FROM admins ORDER BY created_at ASC")
            rows = await cur.fetchall()
            return [int(r["user_id"]) for r in rows]

    async def get_max_seq(self) -> int:
        async with self.connect() as conn:
            cur = await conn.execute("SELECT COALESCE(MAX(seq_no), 0) AS m FROM assets")
            row = await cur.fetchone()
            return int(row["m"] or 0)

    async def insert_asset_ignore(self, asset: Asset) -> bool:
        async with self.connect() as conn:
            cur = await conn.execute(
                """
                INSERT OR IGNORE INTO assets
                (id, seq_no, course, subject, title, date, url, type, key, state, attempts, file_path, tg_msg_id, error)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    asset.id,
                    asset.seq_no,
                    asset.course,
                    asset.subject,
                    asset.title,
                    asset.date,
                    asset.url,
                    asset.type,
                    asset.key,
                    asset.state,
                    asset.attempts,
                    asset.file_path,
                    asset.tg_msg_id,
                    asset.error,
                ),
            )
            if cur.rowcount == 0:
                await conn.execute(
                    """
                    UPDATE assets
                    SET url = ?,
                        state = CASE WHEN state = 'token_expired' THEN 'pending' ELSE state END,
                        error = CASE WHEN state = 'token_expired' THEN NULL ELSE error END,
                        updated_at = datetime('now')
                    WHERE key = ?
                    """,
                    (asset.url, asset.key),
                )
                await conn.commit()
                return False
            await conn.commit()
            return True

    async def fetch_pending_assets(self, limit: int = 50) -> list[Asset]:
        async with self.connect() as conn:
            cur = await conn.execute(
                """
                SELECT * FROM assets
                WHERE state IN (?, ?)
                ORDER BY seq_no ASC
                LIMIT ?
                """,
                (AssetState.PENDING.value, AssetState.DOWNLOADED.value, limit),
            )
            rows = await cur.fetchall()
            return [Asset.from_row(r) for r in rows]

    async def update_asset(
        self,
        asset_id: str,
        *,
        state: str | None = None,
        attempts: int | None = None,
        file_path: str | None = ...,  # type: ignore[assignment]
        tg_msg_id: int | None = ...,  # type: ignore[assignment]
        error: str | None = ...,  # type: ignore[assignment]
    ) -> None:
        fields: list[str] = ["updated_at = datetime('now')"]
        params: list[object] = []
        if state is not None:
            fields.append("state = ?")
            params.append(state)
        if attempts is not None:
            fields.append("attempts = ?")
            params.append(attempts)
        if file_path is not ...:
            fields.append("file_path = ?")
            params.append(file_path)
        if tg_msg_id is not ...:
            fields.append("tg_msg_id = ?")
            params.append(tg_msg_id)
        if error is not ...:
            fields.append("error = ?")
            params.append(error)

        params.append(asset_id)
        sql = f"UPDATE assets SET {', '.join(fields)} WHERE id = ?"
        async with self.connect() as conn:
            await conn.execute(sql, tuple(params))
            await conn.commit()

    async def get_counts(self) -> dict[str, int]:
        counts = {
            "total": 0,
            "pending": 0,
            "downloading": 0,
            "downloaded": 0,
            "uploading": 0,
            "done": 0,
            "failed": 0,
            "token_expired": 0,
            "skipped": 0,
        }
        async with self.connect() as conn:
            cur = await conn.execute("SELECT state, COUNT(*) AS c FROM assets GROUP BY state")
            rows = await cur.fetchall()
            for r in rows:
                st = r["state"]
                cnt = int(r["c"])
                counts[st] = cnt
                counts["total"] += cnt
        return counts

    async def get_type_counts(self) -> dict[str, int]:
        out: dict[str, int] = {}
        async with self.connect() as conn:
            cur = await conn.execute("SELECT type, COUNT(*) AS c FROM assets GROUP BY type")
            for r in await cur.fetchall():
                out[str(r["type"])] = int(r["c"])
        return out

    async def get_failed_assets(self, limit: int = 15) -> list[Asset]:
        async with self.connect() as conn:
            cur = await conn.execute(
                "SELECT * FROM assets WHERE state IN ('failed', 'token_expired') ORDER BY seq_no ASC LIMIT ?",
                (limit,),
            )
            return [Asset.from_row(r) for r in await cur.fetchall()]

    async def retry_failed(self) -> int:
        async with self.connect() as conn:
            cur = await conn.execute(
                """
                UPDATE assets
                SET state = 'pending', attempts = 0, error = NULL, file_path = NULL, updated_at = datetime('now')
                WHERE state IN ('failed', 'token_expired')
                """
            )
            await conn.commit()
            return cur.rowcount

    async def skip_asset(self, seq_no: int | None = None) -> int:
        async with self.connect() as conn:
            if seq_no is not None:
                cur = await conn.execute(
                    "UPDATE assets SET state = 'skipped', updated_at = datetime('now') WHERE seq_no = ? AND state != 'done'",
                    (seq_no,),
                )
            else:
                cur = await conn.execute(
                    "UPDATE assets SET state = 'skipped', updated_at = datetime('now') WHERE state IN ('failed', 'token_expired')"
                )
            await conn.commit()
            return cur.rowcount

    async def reset_all(self, owner_id: int, default_footer: str) -> None:
        """Reset entire queue, manual target channel, footer, pause state, and non-owner admins."""
        async with self.connect() as conn:
            await conn.execute("DELETE FROM assets")
            await conn.execute("DELETE FROM bot_settings")
            await conn.execute("DELETE FROM admins WHERE user_id != ?", (owner_id,))
            await conn.execute("INSERT INTO bot_settings (k, v) VALUES ('footer', ?)", (default_footer,))
            await conn.execute("INSERT INTO bot_settings (k, v) VALUES ('is_paused', '0')")
            await conn.commit()
