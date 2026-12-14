"""``StateStore`` 的 SQLite 实现（条件请求状态 + 失败计数）。"""

from __future__ import annotations

from typing import Dict

from ..acquisition.state import SourceState
from .database import Database, format_ts, parse_ts


class SqliteStateStore:
    """把 :class:`blogfeeds.acquisition.state.SourceState` 持久化到 ``source_state`` 表。"""

    def __init__(self, database: Database) -> None:
        self.db = database

    def get(self, source_id: str) -> SourceState:
        row = self.db.conn.execute(
            "SELECT etag, last_modified, content_hash, last_checked_at, last_success_at,"
            " consecutive_failures, last_status FROM source_state WHERE source_id = ?",
            (source_id,),
        ).fetchone()
        if row is None:
            return SourceState(source_id=source_id)
        return SourceState(
            source_id=source_id,
            etag=row["etag"],
            last_modified=row["last_modified"],
            content_hash=row["content_hash"],
            last_checked_at=parse_ts(row["last_checked_at"]),
            last_success_at=parse_ts(row["last_success_at"]),
            consecutive_failures=int(row["consecutive_failures"]),
            last_status=row["last_status"],
        )

    def put(self, state: SourceState) -> None:
        with self.db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO source_state(source_id, etag, last_modified, content_hash,
                                         last_checked_at, last_success_at,
                                         consecutive_failures, last_status)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(source_id) DO UPDATE SET
                    etag = excluded.etag,
                    last_modified = excluded.last_modified,
                    content_hash = excluded.content_hash,
                    last_checked_at = excluded.last_checked_at,
                    last_success_at = excluded.last_success_at,
                    consecutive_failures = excluded.consecutive_failures,
                    last_status = excluded.last_status
                """,
                (
                    state.source_id,
                    state.etag,
                    state.last_modified,
                    state.content_hash,
                    format_ts(state.last_checked_at),
                    format_ts(state.last_success_at),
                    state.consecutive_failures,
                    state.last_status,
                ),
            )

    def all(self) -> Dict[str, SourceState]:
        rows = self.db.conn.execute("SELECT source_id FROM source_state").fetchall()
        return {row[0]: self.get(row[0]) for row in rows}
