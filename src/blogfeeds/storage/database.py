"""SQLite 连接、迁移与完整性检查（P1-C / P2-B.0 BF-DB-001）。

关键取舍
--------
* **同步 sqlite3**：Python 没有内置异步驱动，引入 aiosqlite 会增加依赖与
  "伪异步"复杂度。因此采用**单写者**策略：采集阶段异步并发，写库阶段串行、
  在一个调用点内完成（一次运行 ≤ 千行级别，实测 < 100ms）。
* **版本化迁移**：``migrations/NNNN_*.sql`` 按版本号升序执行，记录在
  ``schema_migrations`` 表；重复执行是幂等的。
* **每个连接都设置**：``foreign_keys=ON``、``journal_mode=WAL``、
  ``busy_timeout``、``synchronous=NORMAL``（WAL 下的耐久性/性能折中）。
* **显式事务**：写操作一律走 :meth:`Database.transaction`，异常自动回滚。

迁移执行契约（BF-DB-001）
------------------------
* **一个迁移 = 一个事务**：该文件的全部语句与它自己的 ``schema_migrations`` 行必须一起提交。
  因此**不用** ``sqlite3.Connection.executescript()``：它在执行脚本**之前**隐式 COMMIT 当前
  事务、随后在自动提交模式下逐条执行，中途失败时前半段已经落盘，而 Python 侧的
  ``rollback()`` 已无事务可回滚、marker 行也不会写——第二次启动就面对半套 schema。
  另外默认 ``isolation_level=""`` 下 ``sqlite3`` 只为 DML 隐式开事务、**DDL 跑在自动提交模式**，
  所以"外面包一层 BEGIN"只在纯 DML 上看着像样。执行器因此自己开事务并逐语句执行：
  ``BEGIN IMMEDIATE`` → ``conn.execute(每条语句)`` → 写 marker → ``commit()``。
  语句怎么切见 :mod:`blogfeeds.storage.migration_sql`（迁移文件允许的语法写在那里的 docstring）。
* **checksum**：``schema_migrations.checksum`` 记录 ``sha256(迁移文件字节)``，用来发现
  "已应用的文件又被悄悄改写"。摘要必须由字节算出：解码后重编码会改变换行符/BOM。
* **唯一被批准的"迁移文件之外的 schema 变更"**：``checksum`` 列由 :meth:`Database.migrate`
  自举补上（``PRAGMA table_info`` 探测缺列 + ``ALTER TABLE ... ADD COLUMN``）。理由是一个迁移
  无法给自己的记录写 checksum：要写"这个文件的 sha256 是 X"，得先有记录 checksum 的列，而这一
  列只能由定义记录格式的那段代码提供。**除此之外**任何 schema 变更（新增表/列/索引、改 CHECK）
  仍然必须是 ``migrations/NNNN_*.sql``。
* **回填语义**：老库（P1-C 交付）升级时，已应用版本的 checksum 用**当前被接受为基线的文件**
  回填。这只说明"本仓今天认这一份基线"，**不是**当年实际执行过这些字节的证据——P1-C 交付时
  没有记录过文件内容，任何相反的说法都是伪造历史。
* **并发**：``BEGIN IMMEDIATE`` 先拿写锁，**锁内**再读已应用版本；第二个进程要么等到锁后
  看到"已应用"而空转，要么在 ``busy_timeout`` 到期后被拒绝（``StorageError``）。
  不允许两个进程各应用一半。
"""

from __future__ import annotations

import hashlib
import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Sequence, Tuple

from ..domain.errors import StorageError
from ..runtime.logging import get_logger
from .migration_sql import split_sql_statements

logger = get_logger("db")

MIGRATIONS_DIR = Path(__file__).resolve().parent / "migrations"

#: 数据库默认相对路径（相对仓库根），已被 .gitignore 忽略
DEFAULT_DB_RELPATH = Path("data") / "blogfeeds.db"


@dataclass(frozen=True)
class MigrationFile:
    """一个待执行的迁移文件。

    Attributes:
        version: 文件名前 4 位数字。
        path: 文件路径。
        checksum: ``sha256(文件字节)`` 的十六进制摘要。
        sql: 文件按 utf-8 解码后的全文。
    """

    version: int
    path: Path
    checksum: str
    sql: str


class Database:
    """一个数据库文件 + 连接管理 + 迁移。

    Args:
        path: 数据库文件路径；``":memory:"`` 用于测试。
        busy_timeout_ms: 忙等待超时（也是并发迁移的等待上限）。
    """

    def __init__(self, path: Path | str, busy_timeout_ms: int = 5000) -> None:
        self.path = str(path)
        self.busy_timeout_ms = busy_timeout_ms
        self._conn: Optional[sqlite3.Connection] = None

    # ── 连接 ─────────────────────────────────────────────────
    def connect(self) -> sqlite3.Connection:
        """建立（或返回已有）连接，并应用 PRAGMA。

        Raises:
            StorageError: 无法打开数据库，或 PRAGMA 因锁/权限失败。
        """
        if self._conn is not None:
            return self._conn
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        try:
            conn = sqlite3.connect(self.path, timeout=self.busy_timeout_ms / 1000.0)
        except sqlite3.Error as exc:
            raise StorageError("无法打开数据库 %s: %s" % (self.path, exc)) from exc
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA foreign_keys = ON")
            conn.execute("PRAGMA busy_timeout = %d" % self.busy_timeout_ms)
            if self.path != ":memory:":
                self._ensure_wal(conn)
                conn.execute("PRAGMA synchronous = NORMAL")
        except sqlite3.Error as exc:
            # 写锁被别的连接占住时 ``PRAGMA journal_mode`` 也会直接报 busy；
            # 统一包成 StorageError，别让裸 sqlite3 异常漏到调用方。
            conn.close()
            raise StorageError("数据库 %s 的 PRAGMA 设置失败: %s" % (self.path, exc)) from exc
        self._conn = conn
        return conn

    @staticmethod
    def _ensure_wal(conn: sqlite3.Connection) -> None:
        """把连接切到 WAL；已经是 WAL 时不再发变更语句。

        ``PRAGMA journal_mode = WAL`` 即使目标模式与当前一致也会去抢锁，并在别的连接持有
        写锁时**立刻**返回 ``database is locked``（该 PRAGMA 不享受 ``busy_timeout`` 重试）。
        并发迁移时两个连接同时连库是正常情况，所以先读、读到的就是 WAL 时直接跳过。
        """
        if str(conn.execute("PRAGMA journal_mode").fetchone()[0]).lower() == "wal":
            return
        try:
            conn.execute("PRAGMA journal_mode = WAL")
        except sqlite3.Error:
            # 可能另一个连接刚刚把它切成了 WAL：拿到了就继续，没拿到才上报。
            mode = str(conn.execute("PRAGMA journal_mode").fetchone()[0]).lower()
            if mode != "wal":
                raise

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
    def transaction(self, immediate: bool = False) -> Iterator[sqlite3.Connection]:
        """显式事务；异常自动回滚。

        Args:
            immediate: ``True`` 时用 ``BEGIN IMMEDIATE`` 先拿写锁。凡是"先读状态再决定写不写"
                的地方（迁移就是）都必须这样，否则两个连接可能都读到旧状态后各写一半。
        """
        conn = self.connect()
        # BEGIN 失败时本上下文尚未拥有事务，不能回滚调用者已有的事务。
        conn.execute("BEGIN IMMEDIATE" if immediate else "BEGIN")
        try:
            yield conn
            conn.commit()
        except BaseException:
            # 用户中断（KeyboardInterrupt）和任务取消同样必须释放写锁。
            conn.rollback()
            raise

    # ── 迁移 ─────────────────────────────────────────────────
    def applied_versions(self) -> List[int]:
        """返回已应用版本号（升序）。

        表还不存在（全新的库）时返回空列表。
        """
        try:
            rows = self.conn.execute("SELECT version FROM schema_migrations").fetchall()
        except sqlite3.Error:
            return []
        return sorted(int(row[0]) for row in rows)

    def migrate(self, migrations_dir: Optional[Path] = None) -> List[int]:
        """执行未应用的迁移，返回本次实际应用的版本号（升序）。

        Args:
            migrations_dir: 迁移目录；缺省用包内 ``migrations/``。

        Returns:
            本次真正写入 marker 的版本号；幂等重跑返回空列表。

        Raises:
            StorageError: 迁移目录/文件不合规（版本号重复、已应用文件缺失、checksum 不符、
                文件里有事务控制语句）、SQL 执行失败、或写锁等待超时。任何一种失败都不会留下
                部分 schema、部分业务数据或"建好了表却没有版本记录"的状态。
        """
        directory = Path(migrations_dir) if migrations_dir else MIGRATIONS_DIR
        if not directory.is_dir():
            raise StorageError("迁移目录不存在: %s" % directory)
        # 顺序有意如此：装配并去重（只读文件，重复版本号在任何写操作之前就报错）
        # → 自举元数据列 → 回填老库 checksum → 校验已应用迁移 → 才逐个应用。
        files = self._assemble_migrations(directory)
        self._bootstrap_checksum_column()
        if not files and not self.applied_versions():
            # 空目录且一条迁移都没应用 = 迁移文件没被装进包（打包/部署错误），
            # 不能静默返回"迁移成功"；已有应用版本时，缺文件由下面的校验报错。
            raise StorageError("迁移目录为空: %s" % directory)
        self._backfill_checksums(files)
        self._verify_applied(files)

        applied = set(self.applied_versions())
        newly: List[int] = []
        for migration in files:
            if migration.version in applied:
                continue
            if not self._apply_migration(migration):
                continue
            newly.append(migration.version)
            logger.info(
                "db.migrated",
                extra={"version": migration.version, "file": migration.path.name},
            )
        return newly

    def verify_applied_migrations(self, migrations_dir: Optional[Path] = None) -> List[int]:
        """只校验已应用迁移与迁移文件的一致性，**不应用**任何迁移。

        Args:
            migrations_dir: 迁移目录；缺省用包内 ``migrations/``。

        Returns:
            已应用版本号（升序）。

        Raises:
            StorageError: 版本号重复、已应用版本在目录里没有文件、或 checksum 与文件不符。
        """
        directory = Path(migrations_dir) if migrations_dir else MIGRATIONS_DIR
        if not directory.is_dir():
            raise StorageError("迁移目录不存在: %s" % directory)
        self._verify_applied(self._assemble_migrations(directory))
        return sorted(self._applied_checksums())

    def _bootstrap_checksum_column(self) -> None:
        """建 ``schema_migrations`` 并补 ``checksum`` 列（唯一的"迁移文件之外"的 schema 变更）。

        用 ``BEGIN IMMEDIATE`` 做，因为两个进程可能同时自举：都探测到缺列、都去 ADD COLUMN
        的话，后一个会撞 "duplicate column name"。
        """
        try:
            with self.transaction(immediate=True) as conn:
                conn.execute(
                    "CREATE TABLE IF NOT EXISTS schema_migrations ("
                    " version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL, checksum TEXT)"
                )
                columns = {
                    str(row[1]) for row in conn.execute("PRAGMA table_info(schema_migrations)")
                }
                if "checksum" not in columns:
                    conn.execute("ALTER TABLE schema_migrations ADD COLUMN checksum TEXT")
        except sqlite3.Error as exc:
            raise StorageError("迁移元数据自举失败: %s" % exc) from exc

    def _assemble_migrations(self, directory: Path) -> List[MigrationFile]:
        """按版本号装配迁移文件；版本号重复时报错，且一条语句都不执行。"""
        grouped: Dict[int, List[Path]] = {}
        for path in sorted(directory.glob("[0-9][0-9][0-9][0-9]_*.sql")):
            grouped.setdefault(int(path.name.split("_", 1)[0]), []).append(path)
        duplicated = sorted(version for version, paths in grouped.items() if len(paths) > 1)
        if duplicated:
            detail = "; ".join(
                "版本 %d -> %s" % (version, ", ".join(p.name for p in grouped[version]))
                for version in duplicated
            )
            raise StorageError("迁移版本号重复（一条都未执行）: %s" % detail)
        files: List[MigrationFile] = []
        for version in sorted(grouped):
            path = grouped[version][0]
            sql, checksum = self._read_migration(path)
            files.append(MigrationFile(version=version, path=path, checksum=checksum, sql=sql))
        return files

    def _read_migration(self, path: Path) -> Tuple[str, str]:
        """读取迁移文件，返回 ``(SQL 文本, sha256(文件字节))``。

        checksum 必须由**字节**算出：解码后再重编码会改变换行符/BOM，让"同一个文件"算出
        两个不同摘要。
        """
        try:
            raw = path.read_bytes()
        except OSError as exc:
            raise StorageError("无法读取迁移文件 %s: %s" % (path.name, exc)) from exc
        return raw.decode("utf-8"), hashlib.sha256(raw).hexdigest()

    def _applied_checksums(self) -> Dict[int, Optional[str]]:
        """已应用版本 -> 记录的 checksum（``None`` = 老库还没回填）。"""
        try:
            rows = self.conn.execute("SELECT version, checksum FROM schema_migrations").fetchall()
        except sqlite3.Error:
            return {}
        return {int(row[0]): None if row[1] is None else str(row[1]) for row in rows}

    def _backfill_checksums(self, files: Sequence[MigrationFile]) -> List[int]:
        """给"已应用但 checksum 为 NULL"的老库行回填当前基线文件的摘要。

        回填值只代表"本仓今天认这一份基线"（见模块 docstring 的回填语义）。目录里找不到文件的
        行不回填，留给 :meth:`_verify_applied` 报 ``applied_migration_missing``。

        Returns:
            被回填的版本号（升序）。
        """
        by_version = {migration.version: migration for migration in files}
        pending = [
            (by_version[version].checksum, version)
            for version, checksum in sorted(self._applied_checksums().items())
            if checksum is None and version in by_version
        ]
        if not pending:
            return []
        try:
            with self.transaction(immediate=True) as conn:
                for checksum, version in pending:
                    conn.execute(
                        "UPDATE schema_migrations SET checksum = ?"
                        " WHERE version = ? AND checksum IS NULL",
                        (checksum, version),
                    )
        except sqlite3.Error as exc:
            raise StorageError("回填迁移 checksum 失败: %s" % exc) from exc
        return [version for _, version in pending]

    def _verify_applied(self, files: Sequence[MigrationFile]) -> None:
        """校验"已应用版本 <-> 目录文件"的对应关系（checksum 是发现悄悄改写的唯一依据）。"""
        by_version = {migration.version: migration for migration in files}
        for version, checksum in sorted(self._applied_checksums().items()):
            migration = by_version.get(version)
            if migration is None:
                raise StorageError(
                    "applied_migration_missing: 已应用版本 %d 在迁移目录里没有对应文件"
                    "（不要删除已应用的迁移文件）" % version
                )
            if checksum is None:
                raise StorageError(
                    "applied_migration_checksum_missing: 版本 %d 的文件 %s 没有记录 checksum"
                    "（先运行 migrate() 回填）" % (version, migration.path.name)
                )
            if checksum != migration.checksum:
                raise StorageError(
                    "applied_migration_checksum_mismatch: %s 的 checksum 与已应用记录不符"
                    "（记录 %s，当前文件 %s）：已应用的迁移文件不得再修改，"
                    "需要改 schema 请新增迁移编号"
                    % (migration.path.name, checksum, migration.checksum)
                )

    def _apply_migration(self, migration: MigrationFile) -> bool:
        """在**一个**显式事务里执行迁移语句与它的 marker 行。

        Returns:
            ``True`` 表示本次真的应用了；``False`` 表示拿到写锁后发现别的连接已经应用过
            （空转，不算"本次应用"）。
        """
        try:
            statements = split_sql_statements(migration.sql)
        except ValueError as exc:
            raise StorageError("迁移 %s 被拒绝: %s" % (migration.path.name, exc)) from exc
        try:
            with self.transaction(immediate=True) as conn:
                # 写锁已在手：此刻读到的已应用版本才是权威的（并发下另一个进程可能刚提交）
                if migration.version in self.applied_versions():
                    return False
                for statement in statements:
                    conn.execute(statement)
                stamp = _now()
                if migration.path.name == "0004_content_snapshots.sql":
                    # 固定版本回填：不得把哈希与迁移 marker 分成两个事务。
                    from .content_snapshots import backfill_content_snapshots

                    backfill_content_snapshots(conn, stamp)
                self._record_migration(conn, migration.version, stamp, migration.checksum)
        except sqlite3.Error as exc:
            raise StorageError("迁移 %s 失败: %s" % (migration.path.name, exc)) from exc
        return True

    def _record_migration(
        self, conn: sqlite3.Connection, version: int, applied_at: str, checksum: str
    ) -> None:
        """写 marker 行的唯一出口（测试用它注入写失败）。"""
        conn.execute(
            "INSERT INTO schema_migrations(version, applied_at, checksum) VALUES (?, ?, ?)",
            (version, applied_at, checksum),
        )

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
