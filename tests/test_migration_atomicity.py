"""BF-DB-001 回归：迁移原子性、checksum 与并发（P2-B.0 Task 1）。

为什么断言一律走**新连接**
--------------------------
被测连接在失败后可能仍持有"未提交 / 已回滚但同连接看不到差异"的中间状态。用失败的那个
连接自证"没有半套 schema"，等于让被测者给自己出证。因此本文件所有断言都重新打开连接，
只相信磁盘上的持久状态（``schema_objects`` / ``marker_rows`` / ``column_names`` …）。

为什么先用 ``executescript`` 造老库（仅测试装置）
-----------------------------------------------
"P1-C 交付的老库" 就是**当年那条** ``CREATE TABLE schema_migrations(version, applied_at)``
两列表；要复现它，只能按当时的写法造库，而不是用修复后的 :meth:`Database.migrate`。
"""

from __future__ import annotations

import hashlib
import shutil
import sqlite3
import threading
from pathlib import Path
from typing import Any, Dict, FrozenSet, List, Optional, Sequence, Tuple

import pytest

from blogfeeds.domain.errors import StorageError
from blogfeeds.storage import Database

MIGRATIONS_DIR = (
    Path(__file__).resolve().parents[1] / "src" / "blogfeeds" / "storage" / "migrations"
)

#: 仓库里的基线迁移文件；测试只**复制**它，从不修改它的字节
BASELINE = MIGRATIONS_DIR / "0001_initial.sql"


# ───────────────────────── 装置：只看持久状态 ─────────────────────────


def sha256_file(path: Path) -> str:
    """按**字节**计算 sha256（解码后重编码会改变换行符/BOM）。"""
    return hashlib.sha256(path.read_bytes()).hexdigest()


def write_migration(directory: Path, name: str, body: str) -> Path:
    path = directory / name
    path.write_text(body, encoding="utf-8")
    return path


def _connect(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    return conn


def schema_objects(path: Path) -> FrozenSet[str]:
    """库里所有对象的 name（表 / 索引 / 触发器 / 视图）。"""
    conn = _connect(path)
    try:
        rows = conn.execute("SELECT name FROM sqlite_master").fetchall()
    finally:
        conn.close()
    return frozenset(str(row[0]) for row in rows)


def column_names(path: Path, table: str) -> FrozenSet[str]:
    conn = _connect(path)
    try:
        rows = conn.execute("PRAGMA table_info(%s)" % table).fetchall()
    finally:
        conn.close()
    return frozenset(str(row[1]) for row in rows)


def applied_versions(path: Path) -> List[int]:
    db = Database(path)
    try:
        return db.applied_versions()
    finally:
        db.close()


def marker_rows(path: Path) -> List[Tuple[int, Optional[str]]]:
    """``schema_migrations`` 的 (version, checksum) 快照；表不存在时为空。"""
    conn = _connect(path)
    try:
        try:
            rows = conn.execute("SELECT version, checksum FROM schema_migrations").fetchall()
        except sqlite3.Error:
            return []
    finally:
        conn.close()
    return [(int(row[0]), None if row[1] is None else str(row[1])) for row in rows]


def scalar(path: Path, sql: str, params: Sequence[Any] = ()) -> Any:
    conn = _connect(path)
    try:
        row = conn.execute(sql, params).fetchone()
    finally:
        conn.close()
    return None if row is None else row[0]


def table_counts(path: Path) -> Dict[str, int]:
    db = Database(path)
    try:
        return db.table_counts()
    finally:
        db.close()


def integrity(path: Path) -> str:
    conn = _connect(path)
    try:
        row = conn.execute("PRAGMA integrity_check").fetchone()
    finally:
        conn.close()
    return str(row[0]) if row is not None else "unknown"


def foreign_key_violations(path: Path) -> List[Tuple[Any, ...]]:
    conn = _connect(path)
    try:
        return [tuple(row) for row in conn.execute("PRAGMA foreign_key_check")]
    finally:
        conn.close()


# ───────────────────────── 夹具 ─────────────────────────


@pytest.fixture()
def migrations(tmp_path: Path) -> Path:
    """迁移目录的临时副本：0001 按字节复制，仓库里的基线文件不动。"""
    directory = tmp_path / "migrations"
    directory.mkdir()
    shutil.copyfile(BASELINE, directory / BASELINE.name)
    return directory


@pytest.fixture()
def db_path(tmp_path: Path) -> Path:
    return tmp_path / "bf.db"


@pytest.fixture()
def migrated(db_path: Path, migrations: Path) -> Path:
    """已应用 0001 的库（走被测的 ``migrate()``）。"""
    db = Database(db_path)
    try:
        assert db.migrate(migrations) == [1]
    finally:
        db.close()
    return db_path


@pytest.fixture()
def db_with_data(migrated: Path) -> Path:
    """已应用 0001 且带业务数据：一篇文章 + 一个版本 + 一个信源。"""
    db = Database(migrated)
    try:
        with db.transaction() as conn:
            conn.execute(
                "INSERT INTO sources(source_id, name, feed_url, synced_at)"
                " VALUES ('s1', 's1', 'https://s1.invalid/f', '2026-01-01T00:00:00.000000Z')"
            )
            conn.execute(
                "INSERT INTO articles(article_id, source_id, canonical_url, title,"
                " first_seen_at, last_seen_at, current_hash)"
                " VALUES (7, 's1', 'https://example.invalid/a', 'keep me',"
                " '2026-01-01T00:00:00.000000Z', '2026-01-01T00:00:00.000000Z', 'h1')"
            )
            conn.execute(
                "INSERT INTO article_versions(version_id, article_id, version_number,"
                " content_hash, title, fetched_at)"
                " VALUES (11, 7, 1, 'h1', 'keep me', '2026-01-01T00:00:00.000000Z')"
            )
            conn.execute("UPDATE articles SET current_version_id = 11 WHERE article_id = 7")
    finally:
        db.close()
    return migrated


def make_legacy_0001_database(path: Path) -> None:
    """按 P1-C 当年的写法造一个"两列表 + 已有 0001 记录"的老库，并塞进业务行。"""
    conn = sqlite3.connect(str(path))
    try:
        conn.executescript(BASELINE.read_text(encoding="utf-8"))
        conn.execute(
            "INSERT INTO schema_migrations(version, applied_at)"
            " VALUES (1, '2025-12-01T00:00:00.000000Z')"
        )
        conn.execute(
            "INSERT INTO sources(source_id, name, feed_url, synced_at)"
            " VALUES ('legacy', 'legacy', 'https://legacy.invalid/f',"
            " '2025-12-01T00:00:00.000000Z')"
        )
        conn.execute(
            "INSERT INTO articles(article_id, source_id, canonical_url, title,"
            " first_seen_at, last_seen_at, current_hash)"
            " VALUES (7, 'legacy', 'https://legacy.invalid/a', 'legacy article',"
            " '2025-12-01T00:00:00.000000Z', '2025-12-01T00:00:00.000000Z', 'h1')"
        )
        conn.execute(
            "INSERT INTO article_versions(version_id, article_id, version_number,"
            " content_hash, title, fetched_at)"
            " VALUES (11, 7, 1, 'h1', 'legacy article', '2025-12-01T00:00:00.000000Z')"
        )
        conn.execute("UPDATE articles SET current_version_id = 11 WHERE article_id = 7")
        conn.commit()
    finally:
        conn.close()


# ───────────────────────── 原子性 ─────────────────────────


def test_failed_statement_keeps_schema_data_and_versions(
    db_with_data: Path, migrations: Path
) -> None:
    """CREATE TABLE 成功、下一条语句失败：schema / 业务数据 / 已应用版本三者都不得变。"""
    before_objects = schema_objects(db_with_data)
    before_counts = table_counts(db_with_data)
    before_versions = applied_versions(db_with_data)
    assert "half_done" not in before_objects
    write_migration(
        migrations,
        "0002_half_created.sql",
        "CREATE TABLE half_done(x INTEGER);\nINSERT INTO no_such_table VALUES (1);\n",
    )

    with pytest.raises(StorageError):
        db = Database(db_with_data)
        try:
            db.migrate(migrations)
        finally:
            db.close()

    assert "half_done" not in schema_objects(db_with_data)
    assert schema_objects(db_with_data) == before_objects
    assert table_counts(db_with_data) == before_counts
    assert applied_versions(db_with_data) == before_versions == [1]


def test_failed_alter_table_leaves_no_column(migrated: Path, migrations: Path) -> None:
    write_migration(
        migrations,
        "0002_half_alter.sql",
        "ALTER TABLE articles ADD COLUMN memo TEXT;\nSELECT * FROM no_such_table;\n",
    )

    with pytest.raises(StorageError):
        db = Database(migrated)
        try:
            db.migrate(migrations)
        finally:
            db.close()

    assert "memo" not in column_names(migrated, "articles")
    assert applied_versions(migrated) == [1]


def test_failed_migration_keeps_business_values(db_with_data: Path, migrations: Path) -> None:
    write_migration(
        migrations,
        "0002_half_update.sql",
        "UPDATE articles SET title = 'clobbered';\nINSERT INTO no_such_table VALUES (1);\n",
    )

    with pytest.raises(StorageError):
        db = Database(db_with_data)
        try:
            db.migrate(migrations)
        finally:
            db.close()

    assert scalar(db_with_data, "SELECT COUNT(*) FROM articles WHERE title = 'clobbered'") == 0
    assert scalar(db_with_data, "SELECT title FROM articles WHERE article_id = 7") == "keep me"
    assert scalar(db_with_data, "SELECT COUNT(*) FROM articles") == 1
    assert scalar(db_with_data, "SELECT COUNT(*) FROM article_versions") == 1


def test_marker_write_failure_rolls_back_the_migration(
    migrated: Path, migrations: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """marker 写失败 = 迁移没发生：不允许"表建好了但没有版本记录"。"""
    write_migration(migrations, "0002_ok.sql", "CREATE TABLE t_ok(x INTEGER);\n")
    db = Database(migrated)

    def failing_record(
        conn: sqlite3.Connection, version: int, applied_at: str, checksum: str
    ) -> None:
        # 注入真实的约束冲突：version=1 已存在 -> PRIMARY KEY 冲突，marker 根本写不进去
        conn.execute(
            "INSERT INTO schema_migrations(version, applied_at, checksum) VALUES (1, ?, ?)",
            (applied_at, checksum),
        )

    monkeypatch.setattr(db, "_record_migration", failing_record)
    try:
        with pytest.raises(StorageError):
            db.migrate(migrations)
    finally:
        db.close()

    assert "t_ok" not in schema_objects(migrated)
    assert applied_versions(migrated) == [1]


def test_migration_with_trigger_body_and_literal_semicolons_applies(
    migrated: Path, migrations: Path
) -> None:
    """触发器体、字符串里的分号、``--`` 注释都不得被当成语句边界。"""
    write_migration(
        migrations,
        "0002_trigger.sql",
        "-- 头部注释：这里的分号 ; 不是语句边界\n"
        "CREATE TABLE audit_log(msg TEXT);\n"
        "CREATE TABLE guarded(v TEXT CHECK (v <> 'a;b--c'));\n"
        "CREATE TRIGGER guarded_insert AFTER INSERT ON guarded BEGIN\n"
        "  INSERT INTO audit_log(msg) VALUES ('inserted; really'); -- 体内注释 ;\n"
        "  UPDATE audit_log SET msg = msg || '!';\n"
        "END;\n"
        "INSERT INTO guarded(v) VALUES ('ok');\n",
    )

    db = Database(migrated)
    try:
        assert db.migrate(migrations) == [2]
    finally:
        db.close()

    assert {"audit_log", "guarded", "guarded_insert"} <= schema_objects(migrated)
    assert scalar(migrated, "SELECT msg FROM audit_log") == "inserted; really!"
    with pytest.raises(sqlite3.IntegrityError):
        conn = _connect(migrated)
        try:
            conn.execute("INSERT INTO guarded(v) VALUES ('a;b--c')")
        finally:
            conn.close()


def test_baseline_sql_splits_into_one_statement_per_top_level_semicolon() -> None:
    from blogfeeds.storage.migration_sql import split_sql_statements

    statements = split_sql_statements(BASELINE.read_text(encoding="utf-8"))

    # 0001_initial.sql 有 17 条顶层语句（PRAGMA + 9 张表 + 7 个索引）
    assert len(statements) == 17
    assert statements[0].rstrip().endswith("PRAGMA foreign_keys = ON")
    assert all(statement.strip() for statement in statements)
    # 切分后每条语句里都不该再出现分号（顶层分号是唯一的分隔符）
    assert not any(";" in statement for statement in statements)


# ───────────────────────── checksum 与版本校验 ─────────────────────────


def test_edited_migration_file_is_rejected(migrated: Path, migrations: Path) -> None:
    """被悄悄改写的 0001 必须被 checksum 拦住，且新的迁移一条都不执行。"""
    assert marker_rows(migrated) == [(1, sha256_file(BASELINE))]
    write_migration(
        migrations, "0001_initial.sql", BASELINE.read_text(encoding="utf-8") + "\n-- edited\n"
    )
    write_migration(migrations, "0002_ok.sql", "CREATE TABLE t_ok(x INTEGER);\n")

    with pytest.raises(StorageError) as excinfo:
        db = Database(migrated)
        try:
            db.migrate(migrations)
        finally:
            db.close()

    message = str(excinfo.value)
    assert "checksum" in message
    assert "0001_initial.sql" in message
    assert "t_ok" not in schema_objects(migrated)
    assert applied_versions(migrated) == [1]


def test_duplicate_versions_abort_before_any_statement(migrated: Path, migrations: Path) -> None:
    write_migration(migrations, "0002_a.sql", "CREATE TABLE t_a(x INTEGER);\n")
    write_migration(migrations, "0002_b.sql", "CREATE TABLE t_b(x INTEGER);\n")

    with pytest.raises(StorageError) as excinfo:
        db = Database(migrated)
        try:
            db.migrate(migrations)
        finally:
            db.close()

    message = str(excinfo.value)
    assert "0002_a.sql" in message
    assert "0002_b.sql" in message
    assert {"t_a", "t_b"}.isdisjoint(schema_objects(migrated))
    assert applied_versions(migrated) == [1]


def test_empty_migration_directory_is_an_error(db_path: Path, tmp_path: Path) -> None:
    """空目录 = 迁移文件没进包（打包错误），不能静默算作"迁移成功"。"""
    empty = tmp_path / "empty-migrations"
    empty.mkdir()

    with pytest.raises(StorageError) as excinfo:
        db = Database(db_path)
        try:
            db.migrate(empty)
        finally:
            db.close()

    assert "迁移目录为空" in str(excinfo.value)


def test_missing_applied_migration_file_names_the_version(migrated: Path, migrations: Path) -> None:
    (migrations / BASELINE.name).unlink()

    with pytest.raises(StorageError) as excinfo:
        db = Database(migrated)
        try:
            db.migrate(migrations)
        finally:
            db.close()

    message = str(excinfo.value)
    assert "applied_migration_missing" in message
    assert "1" in message


def test_second_migrate_applies_nothing_and_changes_nothing(db_with_data: Path) -> None:
    """重复调用幂等：不新增 marker、不改 schema、不动业务数据（走包内真实迁移目录）。

    ``db_with_data`` 只应用了 0001（夹具只复制基线文件），所以先用 **包内** 目录把 0002/0003
    补上，再对"已到当前版本"的库断言重复 ``migrate()`` 不改任何东西。
    """
    db = Database(db_with_data)
    try:
        assert db.migrate() == [2, 3, 4]
    finally:
        db.close()

    before = (
        schema_objects(db_with_data),
        table_counts(db_with_data),
        marker_rows(db_with_data),
    )

    db = Database(db_with_data)
    try:
        assert db.migrate() == []
        assert db.migrate() == []
    finally:
        db.close()

    assert (
        schema_objects(db_with_data),
        table_counts(db_with_data),
        marker_rows(db_with_data),
    ) == before
    assert integrity(db_with_data) == "ok"


# ───────────────────────── 老库升级 ─────────────────────────


def test_legacy_database_gains_checksum_without_touching_business_rows(
    db_path: Path, migrations: Path
) -> None:
    """P1-C 老库（无 checksum 列）升级：补列 + 回填，业务行与 id 全部存活。"""
    make_legacy_0001_database(db_path)
    assert "checksum" not in column_names(db_path, "schema_migrations")

    db = Database(db_path)
    try:
        assert db.migrate(migrations) == []  # 没有新迁移被应用
    finally:
        db.close()

    assert "checksum" in column_names(db_path, "schema_migrations")
    assert marker_rows(db_path) == [(1, sha256_file(BASELINE))]
    assert applied_versions(db_path) == [1]
    assert scalar(db_path, "SELECT article_id FROM articles WHERE title = 'legacy article'") == 7
    assert scalar(db_path, "SELECT version_id FROM article_versions") == 11
    assert scalar(db_path, "SELECT current_version_id FROM articles WHERE article_id = 7") == 11
    assert integrity(db_path) == "ok"
    assert foreign_key_violations(db_path) == []


# ───────────────────────── 并发 ─────────────────────────


def test_two_concurrent_migrators_apply_each_version_once(db_path: Path, migrations: Path) -> None:
    """两个连接同时迁移：每个版本只应用（记一次），库仍完整。"""
    # 先在主线程把库建出来（0001 已应用、journal_mode 已是 WAL），让两个线程只竞争**迁移事务**。
    # 全新文件上并发连库还会竞争 WAL 切换本身（见证据文件的剩余风险），那不是本用例要测的东西。
    pre = Database(db_path)
    try:
        assert pre.migrate(migrations) == [1]
    finally:
        pre.close()
    write_migration(migrations, "0002_ok.sql", "CREATE TABLE t_ok(x INTEGER);\n")

    barrier = threading.Barrier(2)
    results: List[List[int]] = []
    errors: List[BaseException] = []
    lock = threading.Lock()

    def run_migrator() -> None:
        db = Database(db_path)
        try:
            barrier.wait(timeout=30)
            applied = db.migrate(migrations)
        except BaseException as exc:  # 线程内的异常必须带回主线程断言
            with lock:
                errors.append(exc)
            return
        finally:
            db.close()
        with lock:
            results.append(applied)

    threads = [threading.Thread(target=run_migrator) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)

    assert not any(thread.is_alive() for thread in threads)
    assert errors == []
    assert sorted(applied for chunk in results for applied in chunk) == [2]  # 只应用一次
    assert applied_versions(db_path) == [1, 2]
    assert scalar(db_path, "SELECT COUNT(*) FROM schema_migrations WHERE version = 2") == 1
    assert integrity(db_path) == "ok"
    assert foreign_key_violations(db_path) == []


def test_locked_database_is_rejected_without_partial_schema(
    db_path: Path, migrations: Path
) -> None:
    """写锁被别的连接占住：等 ``busy_timeout`` 后拒绝（StorageError），不落任何语句。"""
    Database(db_path).close()
    holder = sqlite3.connect(str(db_path), timeout=0)
    holder.execute("BEGIN IMMEDIATE")
    try:
        db = Database(db_path, busy_timeout_ms=100)
        try:
            with pytest.raises(StorageError) as excinfo:
                db.migrate(migrations)
        finally:
            db.close()
    finally:
        holder.rollback()
        holder.close()

    lowered = str(excinfo.value).lower()
    assert "locked" in lowered or "busy" in lowered
    assert "schema_migrations" not in schema_objects(db_path)
    assert integrity(db_path) == "ok"
