"""端到端：Source Registry -> 采集 -> 解析 -> 规范化 -> SQLite -> 报告（P1-C）。

全部使用本地 fixture server，不依赖真实网络。
"""

from __future__ import annotations

import asyncio
from pathlib import Path

from acq_server import AcqServer
from blogfeeds.acquisition.service import AcquisitionPolicy
from blogfeeds.application.fetch_service import IngestionRunner
from blogfeeds.domain.config import Settings
from blogfeeds.domain.sources import FeedSource, SourceRegistry
from blogfeeds.domain.url_policy import UrlPolicy
from blogfeeds.storage import Database, RawObjectStore


def build(tmp_path: Path, server: AcqServer, paths, **kwargs) -> IngestionRunner:
    settings = Settings.from_env(
        environ={"BLOG_FEEDS_BASE_DIR": str(tmp_path), "BLOG_FEEDS_HTTP_TIMEOUT": "5"}
    )
    registry = SourceRegistry(
        [
            FeedSource(source_id="src-%d" % i, name="src-%d" % i, feed_url=server.url(path))
            for i, path in enumerate(paths)
        ]
    )
    db = Database(tmp_path / "bf.db")
    db.migrate()
    return IngestionRunner(
        settings=settings,
        registry=registry,
        database=db,
        policy=AcquisitionPolicy(max_attempts=1, request_timeout_seconds=3, retry_seed=0),
        url_policy=UrlPolicy(allowed_hosts=["127.0.0.1"]),
        raw_store=RawObjectStore(tmp_path / "raw"),
        **kwargs,
    )


def test_end_to_end_ingest(tmp_path: Path) -> None:
    with AcqServer() as server:
        runner = build(tmp_path, server, ["/ok.xml", "/atom.xml", "/404"])
        result = asyncio.run(runner.run())

    report = result.report
    assert report.successful_sources == 2
    assert report.failed_sources == 1
    assert result.ingest.new_articles == 3  # 2 RSS + 1 Atom
    counts = runner.db.table_counts()
    assert counts["sources"] == 3
    assert counts["crawl_runs"] == 1
    assert counts["articles"] == 3
    assert counts["article_versions"] == 3
    assert counts["fetch_attempts"] == 3
    assert runner.db.integrity_check() == "ok"
    assert runner.db.foreign_key_check() == []


def test_second_run_is_incremental(tmp_path: Path) -> None:
    with AcqServer() as server:
        runner = build(tmp_path, server, ["/ok.xml"])
        first = asyncio.run(runner.run())
        second = asyncio.run(runner.run())
    assert first.ingest.new_articles == 2
    # 第二次仍是 200（该端点没提供 ETag），但内容相同 -> 不新增文章/版本
    assert second.ingest.new_articles == 0
    assert second.ingest.updated_articles == 0
    assert runner.db.table_counts()["articles"] == 2
    assert runner.db.table_counts()["article_versions"] == 2


def test_conditional_run_reports_not_modified(tmp_path: Path) -> None:
    with AcqServer() as server:
        runner = build(tmp_path, server, ["/conditional.xml"])
        asyncio.run(runner.run())
        second = asyncio.run(runner.run())
    assert second.report.not_modified_sources == 1
    assert second.ingest.new_articles == 0
    state = runner.state_store.get("src-0")
    assert state.etag == '"fixture-etag-v1"'


def test_raw_objects_are_stored_and_referenced(tmp_path: Path) -> None:
    with AcqServer() as server:
        runner = build(tmp_path, server, ["/ok.xml"])
        asyncio.run(runner.run())
    assert runner.db.table_counts()["raw_objects"] == 1
    assert (tmp_path / "raw").is_dir()
    files = list((tmp_path / "raw").rglob("*.xml"))
    assert len(files) == 1
    assert runner.raw_store.verify(files[0].stem)
    assert runner.repository.raw_store.find_orphans(runner.repository.raw_referenced_hashes()) == []


def test_failed_source_is_recorded_but_no_articles(tmp_path: Path) -> None:
    with AcqServer() as server:
        runner = build(tmp_path, server, ["/html.html"])
        result = asyncio.run(runner.run())
    assert result.report.failed_sources == 1
    assert runner.db.table_counts()["articles"] == 0
    attempts = runner.repository.run_attempts(result.report.run_id)
    assert len(attempts) == 1
    assert attempts[0]["status"] == "not_a_feed"


def test_published_dates_are_preserved_not_faked(tmp_path: Path) -> None:
    with AcqServer() as server:
        runner = build(tmp_path, server, ["/ok.xml"])
        asyncio.run(runner.run())
    rows = runner.repository.list_articles()
    published = [r["published_at"] for r in rows]
    assert any(published), "至少一条应保留 Feed 里的发布时间"
    # 未提供发布时间的条目必须保持 None，而不是填抓取时间
    assert any(p is None for p in published)


def test_run_records_are_queryable(tmp_path: Path) -> None:
    with AcqServer() as server:
        runner = build(tmp_path, server, ["/ok.xml"])
        result = asyncio.run(runner.run())
    runs = runner.repository.list_runs()
    assert runs and runs[0]["run_id"] == result.report.run_id
    assert runs[0]["new_articles"] == 2
    assert runs[0]["finished_at"] is not None
