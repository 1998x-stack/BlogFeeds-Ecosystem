"""Task11：真实迁移、快照历史、Unicode 证据与原子性。"""

from __future__ import annotations

import hashlib
import shutil
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator

import pytest

from blogfeeds.acquisition.feedparse import inspect
from blogfeeds.acquisition.normalize import ArticleCandidate, to_candidates
from blogfeeds.domain.errors import StorageError
from blogfeeds.domain.sources import FeedSource
from blogfeeds.processing.extract import ExtractionResult
from blogfeeds.processing.html import TextBlock, to_plain_text
from blogfeeds.storage import Database, Repository
from blogfeeds.storage.content_snapshots import verify_span
from blogfeeds.storage.database import MIGRATIONS_DIR

CLOCK = datetime(2026, 12, 15, tzinfo=timezone.utc)
STAMP = "2026-12-15T00:00:00.000000Z"


@pytest.fixture()
def repo(tmp_path: Path) -> Iterator[Repository]:
    with Database(tmp_path / "snapshots.db") as db:
        assert db.migrate() == [1, 2, 3, 4]
        repository = Repository(db)
        repository.sync_sources(
            [FeedSource(source_id="s", name="s", feed_url="https://example.invalid/feed")]
        )
        yield repository


def ingest(repo: Repository, run_id: str, guid: str = "g", **fields: str) -> int:
    """经真实采集入库入口生成 Feed version。"""
    repo.start_run(run_id, CLOCK, configured_sources=1, enabled_sources=1)
    candidate = ArticleCandidate(
        source_id="s",
        title="技术文章",
        external_id=guid,
        url="https://example.invalid/" + guid,
        discovered_at=CLOCK,
        **fields,
    )
    repo.ingest_source(run_id, "s", [candidate])
    row = repo.db.conn.execute(
        "SELECT current_version_id FROM articles WHERE canonical_url=?",
        (candidate.url,),
    ).fetchone()
    return int(row[0])


def current(repo: Repository, version_id: int) -> int:
    return int(
        repo.db.conn.execute(
            "SELECT snapshot_id FROM current_content_snapshots WHERE version_id=?",
            (version_id,),
        ).fetchone()[0]
    )


def result(version_id: int, text: str, *, source: str = "web_page") -> ExtractionResult:
    blocks = (TextBlock("heading", "技术 🧪", level=2), TextBlock("code", text, language="python"))
    return ExtractionResult(
        version_id=str(version_id),
        content_text=to_plain_text(blocks),
        quality="L2_PARTIAL_CONTENT",
        method="trafilatura",
        extractor_version="fixture@1",
        status="partial",
        blocks=blocks,
        source_kind=source,
        raw_sha256=hashlib.sha256(text.encode()).hexdigest(),
    )


def test_a_b_a_reuses_snapshot_and_old_evidence(repo: Repository) -> None:
    version_id = ingest(repo, "run")
    a = result(version_id, "print('甲')")
    b = result(version_id, "print('乙')")
    repo.apply_extraction(version_id, a)
    first = current(repo, version_id)
    repo.apply_extraction(version_id, b)
    second = current(repo, version_id)
    assert first != second
    repo.apply_extraction(version_id, a)
    assert current(repo, version_id) == first
    repo.apply_extraction(version_id, a)
    assert current(repo, version_id) == first
    conn = repo.db.conn
    assert conn.execute("SELECT COUNT(*) FROM article_versions").fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM content_snapshots").fetchone()[0] == 3
    attempts = conn.execute(
        "SELECT snapshot_id FROM extraction_attempts ORDER BY attempt_id"
    ).fetchall()
    assert [row[0] for row in attempts] == [first, second, first, first]
    row = conn.execute(
        "SELECT * FROM content_blocks WHERE snapshot_id=? AND block_id=1", (first,)
    ).fetchone()
    assert row["kind"] == "code" and row["language"] == "python"
    assert row["start_offset"] == len("技术 🧪\n\n")
    assert verify_span(conn, first, row["start_offset"], row["end_offset"], "print('甲')")
    assert not verify_span(conn, first, row["start_offset"], row["end_offset"], "print('乙')")
    assert not verify_span(conn, first, -1, 3, "技术")
    assert not verify_span(conn, 999999, 0, 1, "x")
    raw_row = conn.execute(
        "SELECT raw_sha256 FROM content_snapshots WHERE snapshot_id=?", (first,)
    ).fetchone()
    assert raw_row[0] == a.raw_sha256
    assert repo.db.integrity_check() == "ok"
    assert repo.db.foreign_key_check() == []


def test_downgrade_retains_current_snapshot_and_records_attempt(repo: Repository) -> None:
    version_id = ingest(repo, "run", summary="摘要")
    repo.apply_extraction(version_id, result(version_id, "正文"))
    first = current(repo, version_id)
    summary = ExtractionResult(
        version_id=str(version_id),
        content_text="摘要",
        quality="L1_FEED_SUMMARY",
        method="feed_inline",
        extractor_version="fixture@1",
        status="failed",
        source_kind="feed_summary",
    )
    assert not repo.apply_extraction(version_id, summary)
    assert current(repo, version_id) == first
    row = repo.db.conn.execute(
        "SELECT snapshot_id FROM extraction_attempts ORDER BY attempt_id DESC LIMIT 1"
    ).fetchone()
    assert row[0] != first
    assert verify_span(repo.db.conn, row[0], 0, 2, "摘要")


def test_snapshot_and_blocks_cannot_be_updated_deleted_or_replaced(repo: Repository) -> None:
    version_id = ingest(repo, "run")
    repo.apply_extraction(version_id, result(version_id, "代码"))
    sid = current(repo, version_id)
    for sql in (
        "UPDATE content_snapshots SET normalized_text='x' WHERE snapshot_id=?",
        "DELETE FROM content_snapshots WHERE snapshot_id=?",
        "UPDATE content_blocks SET language='x' WHERE snapshot_id=?",
        "DELETE FROM content_blocks WHERE snapshot_id=?",
        "INSERT OR REPLACE INTO content_snapshots SELECT * FROM content_snapshots "
        "WHERE snapshot_id=?",
        "INSERT OR REPLACE INTO content_blocks SELECT * FROM content_blocks WHERE snapshot_id=?",
    ):
        with pytest.raises(sqlite3.IntegrityError), repo.db.transaction() as conn:
            conn.execute(sql, (sid,))
    other = ingest(repo, "run2", guid="g2")
    with pytest.raises(sqlite3.IntegrityError), repo.db.transaction() as conn:
        conn.execute(
            "UPDATE current_content_snapshots SET snapshot_id=? WHERE version_id=?",
            (sid, other),
        )


def test_mismatched_blocks_and_version_rollback(repo: Repository) -> None:
    version_id = ingest(repo, "run")
    sid = current(repo, version_id)
    bad = ExtractionResult(
        version_id=str(version_id),
        content_text="a",
        quality="L2_PARTIAL_CONTENT",
        method="trafilatura",
        extractor_version="fixture@1",
        status="partial",
        blocks=(TextBlock("paragraph", "b"),),
    )
    with pytest.raises(StorageError, match="text and blocks differ"):
        repo.apply_extraction(version_id, bad)
    with pytest.raises(StorageError, match="version mismatch"):
        repo.apply_extraction(version_id, result(version_id + 1, "x"))
    assert current(repo, version_id) == sid
    assert repo.db.conn.execute("SELECT COUNT(*) FROM content_snapshots").fetchone()[0] == 1
    assert repo.db.conn.execute("SELECT COUNT(*) FROM extraction_attempts").fetchone()[0] == 0
    assert not repo.db.conn.in_transaction


def test_snapshot_backup_retains_history(repo: Repository, tmp_path: Path) -> None:
    version_id = ingest(repo, "run")
    repo.apply_extraction(version_id, result(version_id, "A"))
    old = current(repo, version_id)
    repo.apply_extraction(version_id, result(version_id, "B"))
    backup = tmp_path / "backup.db"
    repo.db.conn.execute("VACUUM INTO ?", (str(backup),))
    with Database(backup) as restored:
        assert restored.verify_applied_migrations() == [1, 2, 3, 4]
        assert restored.integrity_check() == "ok"
        assert restored.foreign_key_check() == []
        assert verify_span(restored.conn, old, 6, 7, "A")
        assert restored.conn.execute("SELECT COUNT(*) FROM content_snapshots").fetchone()[0] == 3


def test_explicit_feed_content_survives_parser_and_changes_version(repo: Repository) -> None:
    body = """<rss version="2.0" xmlns:content="http://purl.org/rss/1.0/modules/content/">
      <channel><title>test</title><link>https://example.invalid/</link>
      <description>test</description><item><title>技术文章</title>
      <guid>g</guid><link>https://example.invalid/g</link>
      <description>长摘要</description>
      <content:encoded><![CDATA[<p>完整内容</p>]]></content:encoded>
      </item></channel></rss>"""
    inspection = inspect(body)
    candidate = to_candidates("s", inspection, CLOCK)[0]
    assert candidate.summary == "长摘要"
    assert candidate.feed_content is not None and "完整内容" in candidate.feed_content
    first = ingest(repo, "run1", summary="长摘要", feed_content=candidate.feed_content)
    same = ingest(repo, "run2", summary="长摘要", feed_content=candidate.feed_content)
    other = ingest(repo, "run3", summary="长摘要", feed_content="<p>新内容</p>")
    assert first == same and other != first
    summary_only = inspect(
        body.replace("<content:encoded><![CDATA[<p>完整内容</p>]]></content:encoded>", "")
    )
    assert summary_only.entries[0].feed_content is None


def test_upgrade_v3_backfills_only_available_text(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    prior = tmp_path / "v3"
    prior.mkdir()
    for name in ("0001_initial.sql", "0002_article_content.sql", "0003_jobs_and_fts.sql"):
        shutil.copy2(MIGRATIONS_DIR / name, prior / name)
    with Database(tmp_path / "upgrade.db") as db:
        assert db.migrate(prior) == [1, 2, 3]
        with db.transaction() as conn:
            conn.execute(
                "INSERT INTO sources(source_id,name,feed_url,synced_at) "
                "VALUES ('s','s','https://example.invalid/feed',?)",
                (STAMP,),
            )
            conn.execute(
                "INSERT INTO articles(article_id,source_id,title,first_seen_at,last_seen_at,"
                "current_hash) VALUES (7,'s','t',?,?,'h')",
                (STAMP, STAMP),
            )
            conn.execute(
                "INSERT INTO article_versions(version_id,article_id,version_number,content_hash,"
                "title,fetched_at,content_text,content_quality,extraction_method,extraction_status)"
                " VALUES (11,7,1,'h','t',?,'仍可读取','L3_FULL_CONTENT','feed_inline','succeeded')",
                (STAMP,),
            )
            conn.execute("UPDATE articles SET current_version_id=11 WHERE article_id=7")
        before = db.conn.execute(
            "SELECT version,checksum FROM schema_migrations ORDER BY version"
        ).fetchall()
        # 注入 marker 写失败，必须连同 Python 回填和 ALTER TABLE 一起回滚。
        original = db._record_migration

        def fail_marker(
            conn: sqlite3.Connection, version: int, applied_at: str, checksum: str
        ) -> None:
            if version == 4:
                raise sqlite3.OperationalError("injected marker failure")
            original(conn, version, applied_at, checksum)

        with monkeypatch.context() as patch:
            patch.setattr(db, "_record_migration", fail_marker)
            with pytest.raises(StorageError, match="injected marker failure"):
                db.migrate()
        assert db.applied_versions() == [1, 2, 3]
        table = db.conn.execute(
            "SELECT 1 FROM sqlite_master WHERE name='content_snapshots'"
        ).fetchone()
        assert table is None
        assert db.conn.execute("SELECT content_quality FROM article_versions").fetchone()[0] == (
            "L3_FULL_CONTENT"
        )
        assert db.migrate() == [4]
        row = db.conn.execute("SELECT * FROM content_snapshots").fetchone()
        assert row["version_id"] == 11 and row["normalized_text"] == "仍可读取"
        assert row["quality"] == "L1_FEED_SUMMARY"
        assert row["source_kind"] == "legacy_unknown"
        assert row["raw_sha256"] is None and row["raw_object_ref"] is None
        after = db.conn.execute(
            "SELECT version,checksum FROM schema_migrations ORDER BY version"
        ).fetchall()
        assert after[:3] == before
        assert db.conn.execute("SELECT content_hash FROM article_versions").fetchone()[0] == "h"
        assert db.migrate() == []
        assert db.integrity_check() == "ok"
        assert db.foreign_key_check() == []
