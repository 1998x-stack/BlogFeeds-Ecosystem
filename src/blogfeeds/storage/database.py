"""SQLite 连接、迁移与完整性检查（P1-C）。

关键取舍
--------
* **同步 sqlite3**：Python 没有内置异步驱动，引入 aiosqlite 会增加依赖与
  "伪异步"复杂度。因此采用**单写者**策略：采集阶段异步并发，写库阶段串行、
  在一个调用点内完成（一次运行 ≤ 千行级别，实测 < 100ms）。
* **版本化迁移**：``migrations/NNNN_*.sql`` 按文件名顺序执行，记录在
  ``schema_migrations`` 表；重复执行是幂等的。
* **每个连接都设置**：``foreign_keys=ON``、``journal_mode=WAL``、
  ``busy_timeout``、``synchronous=NORMAL``（WAL 下的耐久性/性能折中）。
* **显式事务**：写操作一律走 :meth:`Database.transaction`，异常自动回滚。
"""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Sequence, Tuple

from ..domain.errors import StorageError
from ..runtime.logging import get_logger

logger = get_logger("db")

MIGRATIONS_DIR = Path(__file__).resolve().parent / "migrations"

#: 数据库默认相对路径（相对仓库根），已被 .gitignore 忽略
DEFAULT_DB_RELPATH = Path("data") / "blogfeeds.db"


class Database:
    """一个数据库文件 + 连接管理 + 迁移。

    Args:
        path: 数据库文件路径；``":memory:"`` 用于测试。
        busy_timeout_ms: 忙等待超时。
    """

    def __init__(self, path: Path | str, busy_timeout_ms: int = 5000) -> None:
        self.path = str(path)
        self.busy_timeout_ms = busy_timeout_ms
        self._conn: Optional[sqlite3.Connection] = None

    # ── 连接 ─────────────────────────────────────────────────
    def connect(self) -> sqlite3.Connection:
        """建立（或返回已有）连接，并应用 PRAGMA。"""
        if self._conn is not None:
            return self._conn
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        try:
            conn = sqlite3.connect(self.path, timeout=self.busy_timeout_ms / 1000.0)
        except sqlite3.Error as exc:
            raise StorageError("无法打开数据库 %s: %s" % (self.path, exc)) from exc
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA busy_timeout = %d" % self.busy_timeout_ms)
        if self.path != ":memory:":
            conn.execute("PRAGMA journal_mode = WAL")
            conn.execute("PRAGMA synchronous = NORMAL")
        self._conn = conn
        return conn

    @property
    def conn(self) -> sqlite3.Connection:
        return self.connect()

    def close(self) -> None:
        if self._conn is not None:
            self._conn.close()
            self._conn = None

    def __enter__(self) -> Database:
        self.connect()
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # ── 事务 ─────────────────────────────────────────────────
    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        """显式事务；异常自动回滚。"""
        conn = self.connect()
        try:
            conn.execute("BEGIN")
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise

    # ── 迁移 ─────────────────────────────────────────────────
    def applied_versions(self) -> List[int]:
        try:
            rows = self.conn.execute("SELECT version FROM schema_migrations").fetchall()
        except sqlite3.Error:
            return []
        return sorted(int(row[0]) for row in rows)

    def migrate(self, migrations_dir: Optional[Path] = None) -> List[int]:
        """执行未应用的迁移，返回本次应用的版本号列表。

        Raises:
            StorageError: SQL 执行失败（会回滚该迁移）。
        """
        directory = Path(migrations_dir) if migrations_dir else MIGRATIONS_DIR
        if not directory.is_dir():
            raise StorageError("迁移目录不存在: %s" % directory)
        files = sorted(directory.glob("[0-9][0-9][0-9][0-9]_*.sql"))
        if not files:
            raise StorageError("迁移目录为空: %s" % directory)

        # schema_migrations 自身必须先存在
        self.conn.execute(
            "CREATE TABLE IF NOT EXISTS schema_migrations ("
            " version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL)"
        )
        self.conn.commit()

        applied = set(self.applied_versions())
        newly: List[int] = []
        for path in files:
            version = int(path.name.split("_", 1)[0])
            if version in applied:
                continue
            sql = path.read_text(encoding="utf-8")
            try:
                self.conn.executescript(sql)
                self.conn.execute(
                    "INSERT INTO schema_migrations(version, applied_at) VALUES (?, ?)",
                    (version, _now()),
                )
                self.conn.commit()
            except sqlite3.Error as exc:
                self.conn.rollback()
                raise StorageError("迁移 %s 失败: %s" % (path.name, exc)) from exc
            newly.append(version)
            logger.info("db.migrated", extra={"version": version, "file": path.name})
        return newly

    # ── 完整性 ───────────────────────────────────────────────
    def integrity_check(self) -> str:
        row = self.conn.execute("PRAGMA integrity_check").fetchone()
        return str(row[0]) if row else "unknown"

    def foreign_key_check(self) -> List[Tuple[Any, ...]]:
        return [tuple(row) for row in self.conn.execute("PRAGMA foreign_key_check")]

    def table_counts(self) -> Dict[str, int]:
        tables = [
            "sources",
            "source_state",
            "crawl_runs",
            "fetch_attempts",
            "raw_objects",
            "articles",
            "article_identities",
            "article_versions",
            "article_observations",
        ]
        counts = {}
        for table in tables:
            try:
                counts[table] = int(
                    self.conn.execute("SELECT COUNT(*) FROM %s" % table).fetchone()[0]
                )
            except sqlite3.Error:  # pragma: no cover - 表不存在（未迁移）
                counts[table] = -1
        return counts


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def parse_ts(value: Optional[str]) -> Optional[datetime]:
    """解析数据库里的 UTC 时间字符串。"""
    if not value:
        return None
    try:
        return datetime.strptime(value, "%Y-%m-%dT%H:%M:%S.%fZ").replace(tzinfo=timezone.utc)
    except ValueError:
        try:
            return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
        except ValueError:
            return None


def format_ts(value: Optional[datetime]) -> Optional[str]:
    """把 aware datetime 格式化为数据库存储形式（UTC）。"""
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def quote_ident(name: str) -> str:  # pragma: no cover - 供后续扩展
    return '"%s"' % name.replace('"', '""')


def iter_rows(conn: sqlite3.Connection, sql: str, params: Sequence[Any] = ()) -> List[sqlite3.Row]:
    return list(conn.execute(sql, params))
