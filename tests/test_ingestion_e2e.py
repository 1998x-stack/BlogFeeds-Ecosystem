"""端到端：Source Registry -> 采集 -> 解析 -> 规范化 -> SQLite -> 报告（P1-C）。

全部使用本地 fixture server，不依赖真实网络。
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from acq_server import AcqServer
from blogfeeds.acquisition.service import AcquisitionPolicy
from blogfeeds.application.fetch_service import IngestionRunner
from blogfeeds.domain.config import Settings
from blogfeeds.domain.models import FetchStatus
from blogfeeds.domain.sources import FeedSource, SourceRegistry
from blogfeeds.domain.url_policy import UrlPolicy
from blogfeeds.storage import Database, RawObjectStore


def build(
    tmp_path: Path, server: AcqServer, paths, with_raw_store: bool = True, **kwargs
) -> IngestionRunner:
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
        raw_store=RawObjectStore(tmp_path / "raw") if with_raw_store else None,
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


def test_without_raw_store_ingests_without_dangling_reference(tmp_path: Path) -> None:
    """C1：未配置 raw_store 时 `article_versions.raw_object_hash` 必须是 NULL。

    传一个没被写进 raw_objects 的哈希会撞 `REFERENCES raw_objects(content_hash)`：
    `PRAGMA foreign_keys=ON` 下第一个条目就抛 IntegrityError，该源整事务回滚，
    也就是 `fetch --no-raw` 一篇都入不了库。
    """
    with AcqServer() as server:
        runner = build(tmp_path, server, ["/ok.xml"], with_raw_store=False)
        result = asyncio.run(runner.run())
    assert result.report.successful_sources == 1
    assert result.ingest.new_articles == 2
    hashes = [
        row[0] for row in runner.db.conn.execute("SELECT raw_object_hash FROM article_versions")
    ]
    assert hashes == [None, None]
    assert runner.db.table_counts()["raw_objects"] == 0
    assert runner.db.foreign_key_check() == []


def test_raw_object_hash_reference_matches_stored_objects(tmp_path: Path) -> None:
    """C1：入库引用的哈希必须是真实存过的那个（由 store 决定）而非抓取时的 body 指纹。"""
    with AcqServer() as server:
        runner = build(tmp_path, server, ["/ok.xml"])
        asyncio.run(runner.run())
    hashes = {
        row[0] for row in runner.db.conn.execute("SELECT raw_object_hash FROM article_versions")
    }
    assert hashes == runner.repository.raw_referenced_hashes()
    assert len(hashes) == 1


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


def test_etag_is_not_committed_when_ingest_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """I1：抓取成功但入库没走完（失败/中断）时，新的 ETag 绝不能落盘。

    旧顺序是"抓完就写 ETag"：一旦入库中断，下次带 ``If-None-Match`` 拿到 304，
    那批条目就永远进不了库。BF-RUN-001 之后单个源的入库异常**不再冒出** ``run()``
    （隔离 + 继续下一个源），但"不推进 ETag"这条保证不变，且失败必须记账、run 仍收尾。
    """
    with AcqServer() as server:
        runner = build(tmp_path, server, ["/conditional.xml"])
        original = runner.repository.ingest_source

        def crash(*args: object, **kwargs: object) -> None:
            raise RuntimeError("进程在入库前中断")

        monkeypatch.setattr(runner.repository, "ingest_source", crash)
        failed = asyncio.run(runner.run())
        assert runner.state_store.get("src-0").etag is None, "入库未完成前不得提交 ETag"
        row = runner.repository.get_run(failed.report.run_id)
        assert row is not None and row["finished_at"] is not None
        assert json.loads(str(row["failure_categories"]))["ingest_failed_runtimeerror"] == 1
        assert runner.db.table_counts()["articles"] == 0

        monkeypatch.setattr(runner.repository, "ingest_source", original)
        second = asyncio.run(runner.run())
    assert second.report.source_results[0].status is FetchStatus.OK  # 不是 304
    assert second.ingest.new_articles == 2
    assert runner.state_store.get("src-0").etag == '"fixture-etag-v1"'


def test_not_modified_refreshes_check_time_and_keeps_etag(tmp_path: Path) -> None:
    """I1：304 只刷新 ``last_checked_at``，不改 ETag，且状态在入库路径后提交。"""
    with AcqServer() as server:
        runner = build(tmp_path, server, ["/conditional.xml"])
        asyncio.run(runner.run())
        before = runner.state_store.get("src-0")
        second = asyncio.run(runner.run())
    after = runner.state_store.get("src-0")
    assert second.report.not_modified_sources == 1
    assert after.etag == before.etag == '"fixture-etag-v1"'
    assert after.last_status == "not_modified"
    assert after.last_checked_at is not None
    assert before.last_checked_at is not None
    assert after.last_checked_at >= before.last_checked_at


def test_all_entries_are_ingested_beyond_display_limit(tmp_path: Path) -> None:
    """I2：入库不得被展示用的 ``max_entries_per_summary``（默认 10）截断。

    该设置约束的是 Markdown 摘要里列几条，不是"一篇文章能看到几条"；
    25 条目的 Feed 必须产生 25 篇文章。
    """
    with AcqServer() as server:
        runner = build(tmp_path, server, ["/many.xml"])
        assert runner.settings.max_entries_per_summary == 10  # 展示上限仍是 10
        result = asyncio.run(runner.run())
    assert result.ingest.new_articles == 25
    assert runner.db.table_counts()["articles"] == 25
    assert runner.db.table_counts()["article_versions"] == 25
