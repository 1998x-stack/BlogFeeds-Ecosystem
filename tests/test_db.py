"""SQLite 迁移、完整性、增量入库回归测试（P1-C）。"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from blogfeeds.acquisition.normalize import ArticleCandidate
from blogfeeds.domain.sources import FeedSource
from blogfeeds.storage import Database, RawObjectStore, Repository, SqliteStateStore
from blogfeeds.storage.repository import content_fingerprint


def make_db(path: Path) -> Database:
    db = Database(path)
    db.migrate()
    return db


def repo(db: Database, tmp_path: Path | None = None) -> Repository:
    store = RawObjectStore(tmp_path / "raw") if tmp_path else None
    return Repository(db, store)


def seed_source(repository: Repository, source_id: str = "s1") -> None:
    repository.sync_sources(
        [
            FeedSource(
                source_id=source_id, name=source_id, feed_url="https://%s.invalid/f" % source_id
            )
        ]
    )


def seed_run(repository: Repository, run_id: str = "run-1") -> None:
    """预置一条运行记录（状态 running）。"""
    repository.start_run(
        run_id, datetime.now(timezone.utc), configured_sources=1, enabled_sources=1
    )


def candidate(**kwargs) -> ArticleCandidate:
    defaults: dict = {
        "source_id": "s1",
        "title": "Title",
        "discovered_at": datetime(2026, 6, 19, tzinfo=timezone.utc),
        "external_id": "guid-1",
        "url": "https://example.invalid/a",
        "published_at": datetime(2026, 6, 18, tzinfo=timezone.utc),
        "summary": "body",
    }
    defaults.update(kwargs)
    return ArticleCandidate(**defaults)


# ───────────────────────── 迁移与完整性 ─────────────────────────


def test_migration_from_empty(tmp_path: Path) -> None:
    db = Database(tmp_path / "bf.db")
    assert db.migrate() == [1, 2, 3, 4]
    assert db.migrate() == []  # 幂等
    assert db.integrity_check() == "ok"
    assert db.foreign_key_check() == []
    counts = db.table_counts()
    for table in ("sources", "crawl_runs", "articles", "article_versions", "raw_objects"):
        assert counts[table] == 0


def test_pragmas_are_applied(tmp_path: Path) -> None:
    db = make_db(tmp_path / "bf.db")
    conn = db.conn
    assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    assert conn.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"
    assert int(conn.execute("PRAGMA busy_timeout").fetchone()[0]) > 0


def test_upgrade_from_existing_schema(tmp_path: Path) -> None:
    """已应用过 v1 的库再次迁移不得重复执行、不得报错。"""
    path = tmp_path / "bf.db"
    make_db(path).close()
    db = Database(path)
    assert db.migrate() == []
    db.conn.execute("SELECT 1 FROM schema_migrations").fetchall()


def test_transaction_rollback(tmp_path: Path) -> None:
    db = make_db(tmp_path / "bf.db")
    with pytest.raises(RuntimeError), db.transaction() as conn:
        conn.execute(
            "INSERT INTO sources(source_id,name,feed_url,synced_at) VALUES ('x','x','u','t')"
        )
        raise RuntimeError("boom")
    assert db.table_counts()["sources"] == 0


@pytest.mark.parametrize("error", [KeyboardInterrupt, SystemExit])
def test_transaction_rolls_back_on_process_control_exception(
    tmp_path: Path, error: type[BaseException]
) -> None:
    with make_db(tmp_path / "bf.db") as db:
        with pytest.raises(error), db.transaction(immediate=True) as conn:
            conn.execute(
                "INSERT INTO sources(source_id,name,feed_url,synced_at) VALUES ('x','x','u','t')"
            )
            raise error()
        assert not db.conn.in_transaction
        assert db.table_counts()["sources"] == 0
        with db.transaction(immediate=True) as conn:
            conn.execute(
                "INSERT INTO sources(source_id,name,feed_url,synced_at) VALUES ('y','y','v','t')"
            )
        assert db.table_counts()["sources"] == 1


def test_failed_nested_begin_does_not_rollback_outer_transaction(tmp_path: Path) -> None:
    with make_db(tmp_path / "bf.db") as db:
        with db.transaction() as conn:
            conn.execute(
                "INSERT INTO sources(source_id,name,feed_url,synced_at) VALUES ('x','x','u','t')"
            )
            with pytest.raises(sqlite3.OperationalError), db.transaction():
                pytest.fail("nested BEGIN must fail before entering the body")
            assert conn.in_transaction
            assert db.table_counts()["sources"] == 1
        assert db.table_counts()["sources"] == 1


def test_foreign_key_violation_is_rejected(tmp_path: Path) -> None:
    db = make_db(tmp_path / "bf.db")
    with pytest.raises(sqlite3.IntegrityError), db.transaction() as conn:
        conn.execute("INSERT INTO source_state(source_id) VALUES ('missing')")


# ───────────────────────── 增量入库 ─────────────────────────


def test_first_ingest_creates_article_and_version(tmp_path: Path) -> None:
    db = make_db(tmp_path / "bf.db")
    repository = repo(db)
    seed_source(repository)
    seed_run(repository)
    summary = repository.ingest_source("run-1", "s1", [candidate()])
    assert (summary.new_articles, summary.updated_articles) == (1, 0)
    assert db.table_counts()["articles"] == 1
    assert db.table_counts()["article_versions"] == 1
    assert db.table_counts()["article_observations"] == 1


def test_same_content_does_not_create_new_version(tmp_path: Path) -> None:
    db = make_db(tmp_path / "bf.db")
    repository = repo(db)
    seed_source(repository)
    seed_run(repository)
    repository.ingest_source("run-1", "s1", [candidate()])
    summary = repository.ingest_source("run-1", "s1", [candidate()])
    assert summary.new_articles == 0
    assert summary.updated_articles == 0
    assert summary.unchanged_articles == 1
    assert db.table_counts()["article_versions"] == 1
    assert db.table_counts()["articles"] == 1


def test_content_change_creates_new_version(tmp_path: Path) -> None:
    db = make_db(tmp_path / "bf.db")
    repository = repo(db)
    seed_source(repository)
    seed_run(repository)
    repository.ingest_source("run-1", "s1", [candidate(summary="v1")])
    summary = repository.ingest_source("run-1", "s1", [candidate(summary="v2")])
    assert summary.updated_articles == 1
    versions = repository.article_versions(1)
    assert [v["version_number"] for v in versions] == [1, 2]
    assert versions[0]["summary"] == "v1"
    assert versions[1]["summary"] == "v2"


def test_identity_by_external_id_survives_url_change(tmp_path: Path) -> None:
    db = make_db(tmp_path / "bf.db")
    repository = repo(db)
    seed_source(repository)
    seed_run(repository)
    repository.ingest_source("run-1", "s1", [candidate(url="https://example.invalid/old")])
    summary = repository.ingest_source(
        "run-1", "s1", [candidate(url="https://example.invalid/new")]
    )
    assert summary.new_articles == 0
    assert db.table_counts()["articles"] == 1
    # 身份别名累积：external_id + 旧 URL + 新 URL = 3 条，仍指向同一篇文章
    assert db.table_counts()["article_identities"] == 3


def test_identity_by_url_when_no_external_id(tmp_path: Path) -> None:
    db = make_db(tmp_path / "bf.db")
    repository = repo(db)
    seed_source(repository)
    seed_run(repository)
    repository.ingest_source("run-1", "s1", [candidate(external_id=None)])
    summary = repository.ingest_source("run-1", "s1", [candidate(external_id=None)])
    assert summary.new_articles == 0
    assert db.table_counts()["articles"] == 1


def test_same_article_from_two_sources_stays_separate(tmp_path: Path) -> None:
    """不同信源转载同一文章：保留来源关系，不盲目合并。"""
    db = make_db(tmp_path / "bf.db")
    repository = repo(db)
    repository.sync_sources(
        [
            FeedSource(source_id="s1", name="s1", feed_url="https://s1.invalid/f"),
            FeedSource(source_id="s2", name="s2", feed_url="https://s2.invalid/f"),
        ]
    )
    seed_run(repository)
    repository.ingest_source("run-1", "s1", [candidate()])
    repository.ingest_source("run-1", "s2", [candidate(source_id="s2")])
    assert db.table_counts()["articles"] == 2


def _identity_snapshot(db: Database) -> tuple:
    """取文章/版本的主键与内容指纹，用来断言"重复导入不改写既有行"。"""
    rows = db.conn.execute(
        "SELECT a.article_id, v.version_id, v.content_hash"
        " FROM articles a JOIN article_versions v ON v.article_id = a.article_id"
        " ORDER BY a.article_id, v.version_id"
    ).fetchall()
    return tuple(tuple(row) for row in rows)


def test_duplicate_import_100_times_is_stable(tmp_path: Path) -> None:
    """需求 12.3：同一 Feed 连续导入 100 次，不得产生重复实体或版本。"""
    db = make_db(tmp_path / "bf.db")
    repository = repo(db)
    seed_source(repository)
    seed_run(repository)
    repository.ingest_source("run-1", "s1", [candidate()])
    # 首次导入之后的主键就是"既有实体"：后续 99 次必须复用它们，不得重建。
    after_first = _identity_snapshot(db)
    for _ in range(99):
        repository.ingest_source("run-1", "s1", [candidate()])
    counts = db.table_counts()
    assert counts["articles"] == 1
    assert counts["article_versions"] == 1
    assert counts["article_observations"] == 1
    assert counts["article_identities"] == 2  # external_id + url
    # 100 次导入后 article_id / version_id / content_hash 与第 1 次完全一致
    assert _identity_snapshot(db) == after_first


def test_fingerprint_excludes_discovery_time() -> None:
    a = candidate()
    b = candidate(discovered_at=datetime(2030, 1, 1, tzinfo=timezone.utc))
    assert content_fingerprint(a) == content_fingerprint(b)


def test_observation_is_per_run(tmp_path: Path) -> None:
    db = make_db(tmp_path / "bf.db")
    repository = repo(db)
    seed_source(repository)
    seed_run(repository, "run-1")
    seed_run(repository, "run-2")
    repository.ingest_source("run-1", "s1", [candidate()])
    repository.ingest_source("run-2", "s1", [candidate()])
    assert db.table_counts()["article_observations"] == 2


# ───────────────────────── 原始对象 ─────────────────────────


def test_raw_object_store_is_content_addressed(tmp_path: Path) -> None:
    db = make_db(tmp_path / "bf.db")
    repository = repo(db, tmp_path)
    store = repository.raw_store
    assert store is not None
    digest = store.put(b"abc")
    assert store.exists(digest)
    assert store.verify(digest)
    assert store.put(b"abc") == digest  # 同一内容不重复写
    assert len(list((tmp_path / "raw").rglob("*.xml"))) == 1


def test_raw_object_reference_integrity(tmp_path: Path) -> None:
    db = make_db(tmp_path / "bf.db")
    repository = repo(db, tmp_path)
    payload = b"<rss>content</rss>"
    digest = repository.store_raw(payload, __import__("hashlib").sha256(payload).hexdigest())
    assert digest is not None
    assert db.table_counts()["raw_objects"] == 1
    referenced = repository.raw_referenced_hashes()
    assert digest in referenced
    assert repository.raw_store.find_orphans(referenced) == []


def test_orphan_detection(tmp_path: Path) -> None:
    db = make_db(tmp_path / "bf.db")
    repository = repo(db, tmp_path)
    store = repository.raw_store
    orphan = store.put(b"orphan")
    assert repository.raw_store.find_orphans(repository.raw_referenced_hashes()) != []
    assert orphan


# ───────────────────────── 状态存储 ─────────────────────────


def test_sqlite_state_roundtrip(tmp_path: Path) -> None:
    db = make_db(tmp_path / "bf.db")
    repo0 = repo(db)
    seed_source(repo0)
    store = SqliteStateStore(db)
    assert store.get("s1").etag is None
    from blogfeeds.acquisition.state import SourceState

    store.put(
        SourceState(
            source_id="s1",
            etag='"e1"',
            last_modified="Thu, 19 Jun 2026 02:00:00 GMT",
            content_hash="abc",
            last_checked_at=datetime(2026, 6, 19, tzinfo=timezone.utc),
            last_success_at=datetime(2026, 6, 19, tzinfo=timezone.utc),
            consecutive_failures=0,
            last_status="ok",
        )
    )
    loaded = store.get("s1")
    assert loaded.etag == '"e1"'
    assert loaded.last_status == "ok"
    assert loaded.last_checked_at is not None


# ───────────────────────── 查询 ─────────────────────────


def test_list_articles_and_stats(tmp_path: Path) -> None:
    db = make_db(tmp_path / "bf.db")
    repository = repo(db)
    seed_source(repository)
    seed_run(repository)
    repository.ingest_source(
        "run-1", "s1", [candidate(), candidate(external_id="g2", url="https://example.invalid/b")]
    )
    rows = repository.list_articles()
    assert len(rows) == 2
    stats = repository.stats()
    assert stats["table_counts"]["articles"] == 2
    assert stats["published_at_range"]["earliest"] is not None


def test_finish_run_persists_counts(tmp_path: Path) -> None:
    from blogfeeds.acquisition.service import AcquisitionReport

    db = make_db(tmp_path / "bf.db")
    repository = repo(db)
    seed_source(repository)
    report = AcquisitionReport(run_id="run-x", started_at=datetime.now(timezone.utc))
    repository.start_run(report.run_id, report.started_at, configured_sources=1, enabled_sources=1)
    report.finished_at = datetime.now(timezone.utc) + timedelta(seconds=2)
    report.attempted_sources = 1
    report.successful_sources = 1
    report.failure_categories = {"timeout": 1}
    repository.finish_run(report)
    row = repository.get_run("run-x")
    assert row is not None and row["status"] == "completed"
    assert row["attempted_sources"] == 1
    assert "timeout" in row["failure_categories"]


def test_content_revert_reuses_existing_version(tmp_path: Path) -> None:
    """I4：内容 A -> B -> A 时不得重插哈希 A（会撞 UNIQUE(article_id, content_hash)）。

    语义：当前内容等于**历史上**某一版 -> 不建新版本，把 ``current_version_id``
    指回那一行（回退是真实事件，但不该产生重复版本行）。
    """
    db = make_db(tmp_path / "bf.db")
    repository = repo(db)
    seed_source(repository)
    for run_id in ("run-1", "run-2", "run-3"):
        seed_run(repository, run_id)
    repository.ingest_source("run-1", "s1", [candidate(summary="A")])
    repository.ingest_source("run-2", "s1", [candidate(summary="B")])
    summary = repository.ingest_source("run-3", "s1", [candidate(summary="A")])

    versions = repository.article_versions(1)
    assert [v["version_number"] for v in versions] == [1, 2]
    assert [v["summary"] for v in versions] == ["A", "B"]
    assert db.table_counts()["article_observations"] == 3
    row = db.conn.execute("SELECT current_version_id FROM articles WHERE article_id = 1").fetchone()
    assert int(row[0]) == int(versions[0]["version_id"])
    # 回退改变了"当前内容"，按"有变化"计一次
    assert summary.updated_articles == 1
    assert summary.new_articles == 0
    assert db.integrity_check() == "ok"
