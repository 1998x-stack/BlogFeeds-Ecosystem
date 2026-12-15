"""迁移 0002（正文/质量/提取审计 + 身份冲突 + legacy 账本）回归测试。

覆盖三件事：

* **升级路径**：全新库到 ``[1, 2]``；P1-C 的 v1 老库（只有 0001 的 schema 与两列 marker）
  升级到 2 时 ``article_id`` / ``version_id`` 一个不变，新列拿到确定的默认值；
* **约束**：0002 新增的每个 ``CHECK`` 都真的会拒绝坏值，新表的外键真的会拒绝悬空引用；
* **持久冲突证据**：``Repository`` 记录身份冲突时，除了 P2-B.0 已有的汇总计数/日志，
  还必须写进 ``article_identity_conflicts``。
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Sequence, Tuple

import pytest

from blogfeeds.acquisition.normalize import ArticleCandidate
from blogfeeds.domain.sources import FeedSource
from blogfeeds.storage import Database, Repository
from blogfeeds.storage.database import format_ts
from blogfeeds.storage.repository import IdentityConflictKind

MIGRATIONS_DIR = (
    Path(__file__).resolve().parents[1] / "src" / "blogfeeds" / "storage" / "migrations"
)
BASELINE = MIGRATIONS_DIR / "0001_initial.sql"

CLOCK = datetime(2026, 12, 11, 9, 0, tzinfo=timezone.utc)
STAMP = format_ts(CLOCK)
assert STAMP is not None  # 让类型收窄，也说明 format_ts 对 CLOCK 不会返回 None

#: 0002 为 ``article_versions`` 新增的列（缺一个都算迁移没交付）
NEW_VERSION_COLUMNS = {
    "content_text",
    "content_quality",
    "extraction_method",
    "extractor_version",
    "extraction_status",
    "error_reason",
    "content_length",
}

#: 0002 新建的表
NEW_TABLES = {"extraction_attempts", "article_identity_conflicts", "legacy_import_records"}


# ───────────────────────── 装置 ─────────────────────────


def make_v1_database(path: Path, *, with_data: bool = False) -> None:
    """按 P1-C 当年的写法造一个 v1 库（两列 marker 表 + 0001 schema）。

    不用 ``Database.migrate()``：那会用今天的实现伪造"历史"。测试要复现的是**真的**
    P1-C 交付形态，随后让被测的 :meth:`Database.migrate` 去升级它。
    """
    conn = sqlite3.connect(str(path))
    try:
        conn.executescript(BASELINE.read_text(encoding="utf-8"))
        conn.execute(
            "INSERT INTO schema_migrations(version, applied_at)"
            " VALUES (1, '2025-12-01T00:00:00.000000Z')"
        )
        if with_data:
            conn.execute(
                "INSERT INTO sources(source_id, name, feed_url, synced_at)"
                " VALUES ('legacy', 'legacy', 'https://legacy.invalid/f', ?)",
                (STAMP,),
            )
            conn.execute(
                "INSERT INTO articles(article_id, source_id, canonical_url, title,"
                " first_seen_at, last_seen_at, current_hash)"
                " VALUES (7, 'legacy', 'https://legacy.invalid/a', 'legacy article', ?, ?, 'h1')",
                (STAMP, STAMP),
            )
            conn.execute(
                "INSERT INTO article_versions(version_id, article_id, version_number,"
                " content_hash, title, fetched_at)"
                " VALUES (11, 7, 1, 'h1', 'legacy article', ?)",
                (STAMP,),
            )
            conn.execute("UPDATE articles SET current_version_id = 11 WHERE article_id = 7")
        conn.commit()
    finally:
        conn.close()


def seed_article(db: Database) -> Tuple[int, int]:
    """写入一篇最小文章 + 版本，返回 ``(article_id, version_id)``。"""
    with db.transaction() as conn:
        conn.execute(
            "INSERT INTO sources(source_id, name, feed_url, synced_at)"
            " VALUES ('s1', 's1', 'https://s1.invalid/f', ?)",
            (STAMP,),
        )
        cursor = conn.execute(
            "INSERT INTO articles(source_id, canonical_url, title, first_seen_at,"
            " last_seen_at, current_hash) VALUES ('s1', 'https://e.com/a', 't', ?, ?, 'h1')",
            (STAMP, STAMP),
        )
        article_id = int(cursor.lastrowid or 0)
        cursor = conn.execute(
            "INSERT INTO article_versions(article_id, version_number, content_hash, title,"
            " fetched_at) VALUES (?, 1, 'h1', 't', ?)",
            (article_id, STAMP),
        )
        version_id = int(cursor.lastrowid or 0)
        conn.execute(
            "UPDATE articles SET current_version_id = ? WHERE article_id = ?",
            (version_id, article_id),
        )
    return article_id, version_id


@pytest.fixture()
def migrated(tmp_path: Path) -> Database:
    db = Database(tmp_path / "bf.db")
    assert db.migrate() == [1, 2, 3, 4]
    return db


@pytest.fixture()
def repo(tmp_path: Path) -> Repository:
    db = Database(tmp_path / "bf.db")
    db.migrate()
    repository = Repository(db)
    repository.sync_sources(
        [FeedSource(source_id="s1", name="s1", feed_url="https://s1.invalid/feed")]
    )
    return repository


def cand(**overrides: object) -> ArticleCandidate:
    fields: Dict[str, object] = {
        "source_id": "s1",
        "title": "Title",
        "discovered_at": CLOCK,
        "summary": "body",
    }
    fields.update(overrides)
    return ArticleCandidate(**fields)  # type: ignore[arg-type]


def columns(db: Database, table: str) -> List[str]:
    return [str(row[1]) for row in db.conn.execute("PRAGMA table_info(%s)" % table)]


# ───────────────────────── 全新库 ─────────────────────────


def test_fresh_database_applies_current_migrations(tmp_path: Path) -> None:
    db = Database(tmp_path / "fresh.db")
    try:
        assert db.migrate() == [1, 2, 3, 4]
        assert db.applied_versions() == [1, 2, 3, 4]
        assert set(columns(db, "article_versions")) >= NEW_VERSION_COLUMNS
        assert "language" in columns(db, "articles")
        tables = {
            str(row[0])
            for row in db.conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            ).fetchall()
        }
        assert tables >= NEW_TABLES
        assert db.integrity_check() == "ok"
        assert db.foreign_key_check() == []
        checksums = {
            int(row["version"]): str(row["checksum"])
            for row in db.conn.execute("SELECT version, checksum FROM schema_migrations")
        }
        assert set(checksums) == {1, 2, 3, 4}
        assert all(len(value) == 64 for value in checksums.values())
    finally:
        db.close()


# ───────────────────────── v1 老库升级 ─────────────────────────


def test_upgrade_from_v1_with_data_preserves_ids_and_defaults_new_columns(
    tmp_path: Path,
) -> None:
    path = tmp_path / "v1.db"
    make_v1_database(path, with_data=True)
    before_article_ids = _scalar(path, "SELECT article_id FROM articles ORDER BY article_id")
    before_version_ids = _scalar(
        path, "SELECT version_id FROM article_versions ORDER BY version_id"
    )

    db = Database(path)
    try:
        assert db.migrate() == [2, 3, 4]  # 0001 已应用，新增 0002–0004
        assert db.applied_versions() == [1, 2, 3, 4]
        assert _scalar(path, "SELECT article_id FROM articles") == before_article_ids
        assert _scalar(path, "SELECT version_id FROM article_versions") == before_version_ids
        row = db.conn.execute(
            "SELECT content_text, content_quality, extraction_method, extractor_version,"
            " extraction_status, error_reason, content_length"
            " FROM article_versions WHERE version_id = ?",
            (before_version_ids,),
        ).fetchone()
        assert row["content_text"] is None
        assert row["content_quality"] == "L1_FEED_SUMMARY"
        assert row["extraction_status"] == "not_attempted"
        assert row["extraction_method"] is None
        assert row["extractor_version"] is None
        assert row["error_reason"] is None
        assert row["content_length"] is None
        assert db.conn.execute("SELECT language FROM articles").fetchone()[0] is None
        assert db.integrity_check() == "ok"
        assert db.foreign_key_check() == []
    finally:
        db.close()


def _scalar(path: Path, sql: str) -> int:
    conn = sqlite3.connect(str(path))
    try:
        return int(conn.execute(sql).fetchone()[0])
    finally:
        conn.close()


# ───────────────────────── CHECK 约束 ─────────────────────────


def test_article_version_checks_reject_bad_values(migrated: Database) -> None:
    """0002 的枚举 CHECK 不接受任何拼写变体（``L1`` 也不行）。"""
    _, version_id = seed_article(migrated)
    bad_updates: Sequence[Tuple[str, object]] = (
        ("content_quality", "L9"),
        ("content_quality", "L1"),
        ("extraction_status", "exploded"),
        ("content_length", -1),
    )
    for column, value in bad_updates:
        with pytest.raises(sqlite3.IntegrityError), migrated.transaction() as conn:
            conn.execute(
                "UPDATE article_versions SET %s = ? WHERE version_id = ?" % column,
                (value, version_id),
            )


def test_extraction_attempt_checks_reject_bad_values(migrated: Database) -> None:
    article_id, version_id = seed_article(migrated)
    good = {
        "article_id": article_id,
        "version_id": version_id,
        "method": "trafilatura",
        "extractor_version": "trafilatura@1",
        "content_length": 1200,
        "quality": "L3_FULL_CONTENT",
        "status": "succeeded",
        "created_at": STAMP,
    }
    bad_variants = (
        {"quality": "L9"},
        {"status": "exploded"},
        {"content_length": -1},
    )
    for overrides in bad_variants:
        values = dict(good)
        values.update(overrides)
        with pytest.raises(sqlite3.IntegrityError):
            _insert_extraction_attempt(migrated, values)


def test_identity_conflict_kind_check_rejects_bad_value(migrated: Database) -> None:
    with migrated.transaction() as conn:
        conn.execute(
            "INSERT INTO sources(source_id, name, feed_url, synced_at)"
            " VALUES ('s1', 's1', 'https://s1.invalid/f', ?)",
            (STAMP,),
        )
    with pytest.raises(sqlite3.IntegrityError), migrated.transaction() as conn:
        conn.execute(
            "INSERT INTO article_identity_conflicts("
            " source_id, kind, article_ids, detected_at)"
            " VALUES ('s1', 'not_a_kind', '[1, 2]', ?)",
            (STAMP,),
        )


def _insert_extraction_attempt(db: Database, values: Dict[str, object]) -> None:
    with db.transaction() as conn:
        conn.execute(
            """
            INSERT INTO extraction_attempts(
                article_id, version_id, method, extractor_version, content_length,
                quality, status, created_at)
            VALUES (:article_id, :version_id, :method, :extractor_version, :content_length,
                    :quality, :status, :created_at)
            """,
            values,
        )


# ───────────────────────── 新表形状 + 外键 ─────────────────────────


def test_identity_conflict_table_accepts_evidence_and_enforces_foreign_keys(
    migrated: Database,
) -> None:
    article_id, _ = seed_article(migrated)
    with migrated.transaction() as conn:
        conn.execute("INSERT INTO crawl_runs(run_id, started_at) VALUES ('run-1', ?)", (STAMP,))
        conn.execute(
            "INSERT INTO article_identity_conflicts("
            " run_id, source_id, kind, external_id, url, title, article_ids, detected_at)"
            " VALUES ('run-1', 's1', 'multi_key_different_entity', 'guid-1',"
            " 'https://e.com/b', 'Title', ?, ?)",
            (json.dumps([article_id, article_id + 1]), STAMP),
        )
    row = migrated.conn.execute(
        "SELECT run_id, source_id, kind, article_ids, detected_at FROM article_identity_conflicts"
    ).fetchone()
    assert row["run_id"] == "run-1"
    assert row["source_id"] == "s1"
    assert row["kind"] == "multi_key_different_entity"
    assert json.loads(row["article_ids"]) == [article_id, article_id + 1]
    assert row["detected_at"] == STAMP

    # 悬空 source_id / run_id 都必须被外键拒绝
    for column, value in (("source_id", "missing"), ("run_id", "missing-run")):
        with pytest.raises(sqlite3.IntegrityError), migrated.transaction() as conn:
            conn.execute(
                "INSERT INTO article_identity_conflicts("
                " run_id, source_id, kind, article_ids, detected_at)"
                " VALUES (?, ?, 'multi_key_different_entity', '[1, 2]', ?)",
                (
                    "run-1" if column != "run_id" else value,
                    "s1" if column != "source_id" else value,
                    STAMP,
                ),
            )


def test_legacy_import_records_accepts_bookkeeping_and_enforces_run_foreign_key(
    migrated: Database,
) -> None:
    with migrated.transaction() as conn:
        conn.execute("INSERT INTO crawl_runs(run_id, started_at) VALUES ('run-1', ?)", (STAMP,))
        conn.execute(
            "INSERT INTO legacy_import_records("
            " run_id, path, sha256, parsed_entries, inserted_articles,"
            " inserted_versions, deduplicated, skipped, created_at)"
            " VALUES ('run-1', 'legacy/Daily/summary_2026-01-01.md', ?, 3, 2, 2, 1, 0, ?)",
            ("a" * 64, STAMP),
        )
    row = migrated.conn.execute("SELECT * FROM legacy_import_records").fetchone()
    assert (row["parsed_entries"], row["inserted_articles"]) == (3, 2)
    assert (row["inserted_versions"], row["deduplicated"], row["skipped"]) == (2, 1, 0)

    with pytest.raises(sqlite3.IntegrityError), migrated.transaction() as conn:
        conn.execute(
            "INSERT INTO legacy_import_records(run_id, path, sha256, created_at)"
            " VALUES ('missing-run', 'x.md', ?, ?)",
            ("b" * 64, STAMP),
        )
    with pytest.raises(sqlite3.IntegrityError), migrated.transaction() as conn:
        conn.execute(
            "INSERT INTO legacy_import_records(run_id, path, sha256, skipped, created_at)"
            " VALUES ('run-1', 'x.md', ?, -1, ?)",
            ("b" * 64, STAMP),
        )


def test_extraction_attempts_enforce_article_and_version_foreign_keys(migrated: Database) -> None:
    article_id, version_id = seed_article(migrated)
    good = {
        "article_id": article_id,
        "version_id": version_id,
        "method": "feed_inline",
        "extractor_version": "feed_inline@1",
        "content_length": 1200,
        "quality": "L3_FULL_CONTENT",
        "status": "succeeded",
        "created_at": STAMP,
    }
    _insert_extraction_attempt(migrated, good)
    assert migrated.conn.execute("SELECT COUNT(*) FROM extraction_attempts").fetchone()[0] == 1

    for column in ("article_id", "version_id"):
        values = dict(good)
        values[column] = 999999
        with pytest.raises(sqlite3.IntegrityError):
            _insert_extraction_attempt(migrated, values)


# ───────────────────────── 冲突证据落库 ─────────────────────────


def test_ingest_conflict_is_also_written_to_the_durable_table(repo: Repository) -> None:
    """冲突既保留 P2-B.0 的计数/日志证据，也写进 0002 的逐条证据表。"""
    repo.start_run("run-1", CLOCK, configured_sources=1, enabled_sources=1)
    repo.ingest_source(
        "run-1",
        "s1",
        [cand(external_id="guid-A", title="A", summary="a")],
        observed_at=CLOCK,
    )
    repo.start_run("run-2", CLOCK, configured_sources=1, enabled_sources=1)
    repo.ingest_source(
        "run-2",
        "s1",
        [cand(url="https://e.com/b", title="B", summary="b")],
        observed_at=CLOCK,
    )

    repo.start_run("run-3", CLOCK, configured_sources=1, enabled_sources=1)
    summary = repo.ingest_source(
        "run-3",
        "s1",
        [cand(external_id="guid-A", url="https://e.com/b", title="A", summary="a")],
        observed_at=CLOCK,
    )

    assert summary.identity_conflicts == {IdentityConflictKind.MULTI_KEY_DIFFERENT_ENTITY.value: 1}
    row = repo.db.conn.execute("SELECT * FROM article_identity_conflicts").fetchone()
    assert row["run_id"] == "run-3"
    assert row["source_id"] == "s1"
    assert row["kind"] == IdentityConflictKind.MULTI_KEY_DIFFERENT_ENTITY.value
    assert row["external_id"] == "guid-A"
    assert row["url"] == "https://e.com/b"
    assert row["title"] == "A"
    assert len(json.loads(row["article_ids"])) == 2
    assert row["detected_at"] == STAMP
    run = repo.get_run("run-3")
    assert run is not None
    assert (
        json.loads(str(run["failure_categories"]))["identity_conflict_multi_key_different_entity"]
        == 1
    )


# ───────────────────────── 幂等 ─────────────────────────


def test_second_migrate_is_a_no_op(migrated: Database) -> None:
    _, version_id = seed_article(migrated)
    before = (
        migrated.applied_versions(),
        columns(migrated, "article_versions"),
        migrated.conn.execute("SELECT COUNT(*) FROM article_versions").fetchone()[0],
    )
    try:
        assert migrated.migrate() == []
        assert migrated.migrate() == []
        assert (
            migrated.applied_versions(),
            columns(migrated, "article_versions"),
            migrated.conn.execute("SELECT COUNT(*) FROM article_versions").fetchone()[0],
        ) == before
        assert (
            migrated.conn.execute(
                "SELECT version_id FROM article_versions WHERE version_id = ?", (version_id,)
            ).fetchone()[0]
            == version_id
        )
        assert migrated.integrity_check() == "ok"
        assert migrated.foreign_key_check() == []
    finally:
        migrated.close()


def test_optional_v1_checksum_is_backfilled_before_0002(tmp_path: Path) -> None:
    """v1 老库没有 checksum：升级必须先回填 0001，再应用 0002（否则第一条校验就失败）。"""
    path = tmp_path / "v1.db"
    make_v1_database(path)
    db = Database(path)
    try:
        assert db.migrate() == [2, 3, 4]
        checksums = {
            int(row["version"]): str(row["checksum"])
            for row in db.conn.execute("SELECT version, checksum FROM schema_migrations")
        }
        assert len(checksums[1]) == 64
        assert len(checksums[2]) == 64
    finally:
        db.close()
