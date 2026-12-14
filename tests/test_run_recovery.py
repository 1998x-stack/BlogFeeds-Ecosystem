"""BF-RUN-001：run 生命周期前移到抓取之前、陈旧 run 恢复、单源入库失败隔离。

修复前的生命周期（缺陷）
------------------------
```text
IngestionRunner.run()
  ├─ sync_sources()
  ├─ await service.run()        92 个源全部抓完（实测 77 s）—— 库里**没有**本次 run 的任何行
  ├─ start_run(report)          抓完之后才写；此刻崩溃 = 这轮从未存在过
  ├─ 逐源 record_attempt / ingest_source / commit_state   一个源入库抛错 -> 后面的源全丢
  └─ finish_run(report)         不走完就永远是 status='running'，没有任何代码路径会收尾
```

修复后的生命周期
----------------
```text
ensure_schema()
  -> recover_stale_runs(now, stale_after_seconds)   上一轮被 kill -9 的 running 行 -> failed
  -> sync_sources()
  -> start_run(run_id, started_at, status='running') 抓取**之前**就落库（可复用同一 run_id）
  -> await service.run(run_id=...)                   attempt_sink 每次尝试、result_sink 每源收尾
  -> 逐源 ingest_source（一源一事务）+ 成功才 commit_state（推进 ETag）
  -> finish_run(report, status=cancelled|failed|completed)
```

本文件按"缺陷 -> 断言"逐条对应：run 行的**抓取期可见性**、抓取期/入库期崩溃后的可恢复性、
陈旧 run 的 `abandoned` 证据（只碰 `running` 行、幂等）、单源入库失败（外键违约 / 真空锁库）
不污染其它源、重复 `run_id` 的续跑语义、重跑不重复插文章、以及 BF-ID-001 的
`identity_conflicts` 合并必须仍然落到 `crawl_runs.failure_categories`。
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional

import pytest

from acq_server import AcqServer
from blogfeeds.acquisition.normalize import ArticleCandidate
from blogfeeds.acquisition.service import AcquisitionPolicy, AcquisitionReport
from blogfeeds.acquisition.state import utcnow
from blogfeeds.application import fetch_service
from blogfeeds.application.fetch_service import IngestionRunner
from blogfeeds.domain.config import Settings
from blogfeeds.domain.sources import FeedSource, SourceRegistry
from blogfeeds.domain.url_policy import UrlPolicy
from blogfeeds.storage import Database, RawObjectStore
from blogfeeds.storage.database import format_ts


def build(
    tmp_path: Path,
    server: AcqServer,
    paths: List[str],
    *,
    busy_timeout_ms: int = 5000,
    stale_after_seconds: float = 3600.0,
) -> IngestionRunner:
    """构造一个指向 fixture server 的 runner（数据库在 ``tmp_path/bf.db``）。"""
    settings = Settings.from_env(
        environ={"BLOG_FEEDS_BASE_DIR": str(tmp_path), "BLOG_FEEDS_HTTP_TIMEOUT": "5"}
    )
    registry = SourceRegistry(
        [
            FeedSource(source_id="src-%d" % i, name="src-%d" % i, feed_url=server.url(path))
            for i, path in enumerate(paths)
        ]
    )
    db = Database(tmp_path / "bf.db", busy_timeout_ms=busy_timeout_ms)
    db.migrate()
    return IngestionRunner(
        settings=settings,
        registry=registry,
        database=db,
        policy=AcquisitionPolicy(max_attempts=1, request_timeout_seconds=3, retry_seed=0),
        url_policy=UrlPolicy(allowed_hosts=["127.0.0.1"]),
        raw_store=RawObjectStore(tmp_path / "raw"),
        stale_after_seconds=stale_after_seconds,
    )


def count(runner: IngestionRunner, sql: str, params: Any = ()) -> int:
    return int(runner.db.conn.execute(sql, params).fetchone()[0])


def categories(runner: IngestionRunner, run_id: str) -> Dict[str, Any]:
    """读落库后的 ``crawl_runs.failure_categories``（不是内存里的计数）。"""
    row = runner.repository.get_run(run_id)
    assert row is not None, "run %s 未落库" % run_id
    return json.loads(str(row["failure_categories"]))


def observation_source_ids(runner: IngestionRunner, run_id: str) -> List[str]:
    """该 run 下每一行观察记录属于哪个信源（"入库循环走到了哪一步"的持久证据）。"""
    rows = runner.db.conn.execute(
        "SELECT a.source_id FROM article_observations o"
        " JOIN articles a ON a.article_id = o.article_id"
        " WHERE o.run_id = ? ORDER BY a.source_id, o.observation_id",
        (run_id,),
    ).fetchall()
    return [str(row[0]) for row in rows]


def seed_article(runner: IngestionRunner, run_id: str, source_id: str, **fields: Any) -> None:
    """用 ``ingest_source`` 预置一篇历史文章（身份键由用例给出）。"""
    runner.repository.ingest_source(
        run_id,
        source_id,
        [
            ArticleCandidate(
                source_id=source_id,
                title=str(fields.pop("title", "seeded")),
                discovered_at=utcnow(),
                **fields,
            )
        ],
    )


# ───────────────────── 核心复现：抓取期间 run 行必须已存在 ─────────────────────


def test_run_row_exists_while_fetching(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """抓取进行中就能查到 status='running' 的行（修复前：抓完才写，抓取期间 0 行）。

    探针放在 ``Repository.store_raw`` —— 它在**每个成功响应**解析后、入库之前被调用，
    也就是"抓取阶段正在进行"的真实时刻（不是抓完之后补看）。
    """
    with AcqServer() as server:
        runner = build(tmp_path, server, ["/ok.xml", "/atom.xml"])
        original_store_raw = runner.repository.store_raw
        original_progress = runner.repository.note_run_progress
        seen: List[Dict[str, Any]] = []
        progress: List[tuple] = []

        def spy_store_raw(payload: bytes, *args: Any, **kwargs: Any) -> Optional[str]:
            row = runner.repository.get_run("visible-run")
            seen.append(
                {
                    "row": row,
                    "runs": count(runner, "SELECT COUNT(*) FROM crawl_runs"),
                }
            )
            return original_store_raw(payload, *args, **kwargs)

        def spy_progress(run_id: str, *, attempted: int, failed: int) -> None:
            original_progress(run_id=run_id, attempted=attempted, failed=failed)
            row = runner.repository.get_run(run_id)
            assert row is not None
            # 抓取阶段就在刷新库里的计数：没有任何东西只活在内存里
            progress.append((attempted, failed, int(row["attempted_sources"])))

        monkeypatch.setattr(runner.repository, "store_raw", spy_store_raw)
        monkeypatch.setattr(runner.repository, "note_run_progress", spy_progress)
        result = asyncio.run(runner.run(run_id="visible-run"))
        row = runner.repository.get_run("visible-run")

    assert len(seen) == 2, "两个成功响应前后都应该被探针看到"
    for probe in seen:
        assert probe["row"] is not None, "抓取期间 run 行必须已经存在"
        assert probe["row"]["status"] == "running"
        assert probe["row"]["finished_at"] is None
        assert probe["runs"] == 1, "抓取期间不得凭空多出第二行"
    assert progress == [(1, 0, 1), (2, 0, 2)], "每源收尾即刷新 attempted_sources"
    assert result.ingest.new_articles == 3
    assert row is not None and row["status"] == "completed"
    assert row["attempted_sources"] == 2 and row["successful_sources"] == 2


# ───────────────────── 崩溃：抓取阶段 / 入库阶段 ─────────────────────


def test_crash_during_fetch_keeps_recoverable_trace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """抓取阶段崩溃：run 行已存在（修复前一行都没有），恢复后不得停在 running。"""
    with AcqServer() as server:
        runner = build(tmp_path, server, ["/ok.xml"])

        class CrashingService(fetch_service.AcquisitionService):
            """真的抓完一轮，然后模拟进程在"抓取阶段末尾"崩掉。"""

            async def run(
                self,
                sources: Optional[Any] = None,
                run_id: Optional[str] = None,
            ) -> AcquisitionReport:
                await super().run(sources=sources, run_id=run_id)
                raise RuntimeError("进程在抓取阶段崩溃")

        monkeypatch.setattr(fetch_service, "AcquisitionService", CrashingService)
        with pytest.raises(RuntimeError):
            asyncio.run(runner.run(run_id="crash-fetch"))

        crashed = runner.repository.get_run("crash-fetch")
        assert crashed is not None, "崩溃前 run 行必须已经落库"
        assert crashed["status"] == "running" and crashed["finished_at"] is None
        assert len(runner.repository.run_attempts("crash-fetch")) == 1, "抓取尝试已逐次落库"
        assert count(runner, "SELECT COUNT(*) FROM articles") == 0, "还没来得及入库"

        recovered = runner.repository.recover_stale_runs(now=utcnow(), stale_after_seconds=0)
        assert [dict(item)["run_id"] for item in recovered] == ["crash-fetch"]
        row = runner.repository.get_run("crash-fetch")
        assert row is not None and row["status"] == "failed"
        payload = categories(runner, "crash-fetch")["abandoned"]
        assert payload["reason"] == "stale_running_on_startup"
        assert payload["started_at"] and payload["detected_at"]
        assert payload["attempts"] == 1 and payload["last_attempt_at"]


def test_crash_inside_ingest_loop_keeps_persisted_articles(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """入库循环中途崩溃：已提交的源留在库里，run 可恢复，后面的源没有被静默当成处理过。

    ``SystemExit`` 刻意选来模拟"进程死掉"：它不会被"一个源一个 try"的 ``except Exception``
    吞掉，也不会执行 ``finish_run()`` —— 与 ``kill -9`` 的后果（run 停在 running）一致。
    后面那个源**有**抓取尝试行（抓取阶段已经跑完）但**没有**观察记录：这正是"没被处理"
    的可核对证据，配合恢复后的 ``abandoned.attempts`` 就能看出这轮走到了哪。
    """
    with AcqServer() as server:
        runner = build(tmp_path, server, ["/ok.xml", "/atom.xml"], stale_after_seconds=0)
        original = runner.repository.ingest_source
        seen_sources: List[str] = []

        def crash_on_second_source(*args: Any, **kwargs: Any) -> Any:
            source_id = str(kwargs["source_id"])
            seen_sources.append(source_id)
            if len(seen_sources) == 2:
                raise SystemExit("进程在入库循环中途死掉")
            return original(*args, **kwargs)

        monkeypatch.setattr(runner.repository, "ingest_source", crash_on_second_source)
        with pytest.raises(SystemExit):
            asyncio.run(runner.run(run_id="crash-ingest"))

        crashed = runner.repository.get_run("crash-ingest")
        assert crashed is not None and crashed["status"] == "running"
        assert count(runner, "SELECT COUNT(*) FROM articles") == 2, "第一个源的事务已提交"
        assert observation_source_ids(runner, "crash-ingest") == ["src-0", "src-0"]
        assert len(runner.repository.run_attempts("crash-ingest")) == 2, "两个源都抓过了"

        monkeypatch.setattr(runner.repository, "ingest_source", original)
        again = asyncio.run(runner.run())

        assert again.ingest.new_articles == 1, "第二个源（/atom.xml）补入库"
        assert count(runner, "SELECT COUNT(*) FROM articles") == 3
        recovered = runner.repository.get_run("crash-ingest")
        assert recovered is not None and recovered["status"] == "failed"
        payload = categories(runner, "crash-ingest")["abandoned"]
        assert payload["reason"] == "stale_running_on_startup"
        assert payload["attempts"] == 2, "恢复证据显示抓取已完成、入库没走完"


# ───────────────────── 陈旧 run 恢复：只碰 running、幂等 ─────────────────────


def test_stale_running_run_is_recovered_as_failed_with_abandoned_evidence(
    tmp_path: Path,
) -> None:
    """手工留一条 2 小时前的 running 行 -> failed + 结构化证据；第二次调用一个字节都不改。"""
    with AcqServer() as server:
        runner = build(tmp_path, server, ["/ok.xml"])
        runner.repository.sync_sources(runner.registry.all())
        old = utcnow() - timedelta(hours=2)
        assert runner.repository.start_run("stale-1", old, configured_sources=1, enabled_sources=1)
        runner.repository.record_attempt(
            run_id="stale-1",
            source_id="src-0",
            attempt_number=1,
            status="timeout",
            error_code="timeout",
            created_at=old + timedelta(seconds=5),
        )

        recovered = runner.repository.recover_stale_runs(now=utcnow(), stale_after_seconds=3600)
        assert [item["run_id"] for item in recovered] == ["stale-1"]
        assert recovered[0]["attempts"] == 1

        row = runner.repository.get_run("stale-1")
        assert row is not None and row["status"] == "failed"
        assert row["finished_at"] is not None
        payload = categories(runner, "stale-1")["abandoned"]
        assert payload == {
            "detected_at": row["finished_at"],
            "started_at": format_ts(old),
            "reason": "stale_running_on_startup",
            "last_attempt_at": format_ts(old + timedelta(seconds=5)),
            "attempts": 1,
        }

        # 幂等：第二次恢复没有任何行被选中，那份证据也没被改写
        assert runner.repository.recover_stale_runs(now=utcnow(), stale_after_seconds=3600) == []
        assert runner.repository.get_run("stale-1") == row


def test_recovery_ignores_runs_younger_than_the_threshold(tmp_path: Path) -> None:
    """并发长跑不能被误判：刚开跑的 running 行在阈值内一律不动（默认 3600s）。"""
    with AcqServer() as server:
        runner = build(tmp_path, server, ["/ok.xml"])
        assert runner.repository.start_run(
            "young-1", utcnow() - timedelta(seconds=5), configured_sources=1, enabled_sources=1
        )
        assert runner.repository.recover_stale_runs(now=utcnow(), stale_after_seconds=3600) == []
        row = runner.repository.get_run("young-1")
        assert row is not None and row["status"] == "running"
        assert categories(runner, "young-1") == {}


def test_recovery_never_touches_finished_runs(tmp_path: Path) -> None:
    """已完成/已取消的行即使很老也不许被改写（绝不静默改写历史）。"""
    with AcqServer() as server:
        runner = build(tmp_path, server, ["/ok.xml"])
        old = utcnow() - timedelta(days=1)
        for run_id, status in (("done-1", "completed"), ("cancelled-1", "cancelled")):
            assert runner.repository.start_run(run_id, old, configured_sources=1, enabled_sources=1)
            report = AcquisitionReport(run_id=run_id, started_at=old, finished_at=utcnow())
            runner.repository.finish_run(report, status=status)

        assert runner.repository.recover_stale_runs(now=utcnow(), stale_after_seconds=0) == []
        done = runner.repository.get_run("done-1")
        cancelled = runner.repository.get_run("cancelled-1")
        assert done is not None and done["status"] == "completed"
        assert cancelled is not None and cancelled["status"] == "cancelled"
        assert categories(runner, "done-1") == {}
        assert categories(runner, "cancelled-1") == {}


def test_startup_recovers_stale_runs_before_fetching(tmp_path: Path) -> None:
    """恢复挂在 ``run()`` 的启动路径上：不用人工调用，下一次运行就把上一轮的尸体收掉。"""
    with AcqServer() as server:
        runner = build(tmp_path, server, ["/ok.xml"])
        runner.repository.sync_sources(runner.registry.all())
        old = utcnow() - timedelta(hours=2)
        assert runner.repository.start_run(
            "left-running", old, configured_sources=1, enabled_sources=1
        )

        result = asyncio.run(runner.run())

        assert result.report.successful_sources == 1
        stale = runner.repository.get_run("left-running")
        assert stale is not None and stale["status"] == "failed"
        assert categories(runner, "left-running")["abandoned"]["reason"] == (
            "stale_running_on_startup"
        )
        fresh = runner.repository.get_run(result.report.run_id)
        assert fresh is not None and fresh["status"] == "completed"


# ───────────────────── 单源入库失败隔离 ─────────────────────


def test_one_source_ingest_failure_does_not_poison_the_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """一个源入库撞外键违约：它自己失败记账、ETag 不推进，下一个源照常入库、run 收尾。"""
    with AcqServer() as server:
        runner = build(tmp_path, server, ["/ok.xml", "/atom.xml"])
        original = runner.repository.ingest_source

        def boom(run_id: str, source_id: str, candidates: Any, **kwargs: Any) -> Any:
            if source_id == "src-0":
                raise sqlite3.IntegrityError("FOREIGN KEY constraint failed")
            return original(run_id=run_id, source_id=source_id, candidates=candidates, **kwargs)

        monkeypatch.setattr(runner.repository, "ingest_source", boom)
        result = asyncio.run(runner.run())
        row = runner.repository.get_run(result.report.run_id)
        attempts = runner.repository.run_attempts(result.report.run_id)

    assert result.ingest.new_articles == 1, "只有 /atom.xml 的那一条进了库"
    assert row is not None and row["status"] == "completed"
    assert row["failed_sources"] == 1 and row["successful_sources"] == 1
    assert categories(runner, result.report.run_id)["ingest_failed_integrity"] == 1
    assert runner.state_store.get("src-0").etag is None, "入库失败不得推进 ETag"
    ingest_failures = [a for a in attempts if a["status"] == "ingest_failed"]
    assert [a["source_id"] for a in ingest_failures] == ["src-0"]
    assert ingest_failures[0]["error_code"] == "ingest_failed"
    assert "IntegrityError" in str(ingest_failures[0]["error_message"])
    assert runner.db.foreign_key_check() == []
    assert runner.db.integrity_check() == "ok"


def test_database_locked_is_a_classified_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """真的锁库（第二个连接 ``BEGIN EXCLUSIVE``）：该源分类失败、库不出坏状态、下一个源成功。

    不是"注入一个写着 locked 的异常"：锁由另一个连接真实持有，``busy_timeout`` 到期后
    ``sqlite3`` 自己抛出 ``database is locked``，走的是同一条分类路径。
    """
    with AcqServer() as server:
        runner = build(tmp_path, server, ["/ok.xml", "/atom.xml"], busy_timeout_ms=50)
        original = runner.repository.ingest_source

        def while_locked(run_id: str, source_id: str, candidates: Any, **kwargs: Any) -> Any:
            if source_id != "src-0":
                return original(run_id=run_id, source_id=source_id, candidates=candidates, **kwargs)
            other = sqlite3.connect(str(runner.db.path), timeout=0.05, isolation_level=None)
            other.execute("BEGIN EXCLUSIVE")
            try:
                return original(run_id=run_id, source_id=source_id, candidates=candidates, **kwargs)
            finally:
                other.rollback()
                other.close()

        monkeypatch.setattr(runner.repository, "ingest_source", while_locked)
        result = asyncio.run(runner.run())
        row = runner.repository.get_run(result.report.run_id)

    assert result.ingest.new_articles == 1
    assert row is not None and row["status"] == "completed"
    assert row["failed_sources"] == 1
    assert categories(runner, result.report.run_id)["ingest_failed_operational"] == 1
    assert runner.state_store.get("src-0").etag is None
    assert runner.db.table_counts()["articles"] == 1
    assert runner.db.integrity_check() == "ok"
    assert runner.db.foreign_key_check() == []


# ───────────────────── 重复 run_id / 重跑幂等 ─────────────────────


def test_repeated_run_id_is_resumed_without_duplicates(tmp_path: Path) -> None:
    """同一 run_id 跑两遍：复用那一行（续跑），不新建行、不重复插文章/观察。"""
    with AcqServer() as server:
        runner = build(tmp_path, server, ["/ok.xml"])
        first = asyncio.run(runner.run(run_id="fixed-run"))
        second = asyncio.run(runner.run(run_id="fixed-run"))
        row = runner.repository.get_run("fixed-run")

    assert first.ingest.new_articles == 2
    assert second.ingest.new_articles == 0
    assert count(runner, "SELECT COUNT(*) FROM crawl_runs") == 1
    assert count(runner, "SELECT COUNT(*) FROM articles") == 2
    assert count(runner, "SELECT COUNT(*) FROM article_observations") == 2
    assert row is not None and row["status"] == "completed"


def test_rerun_does_not_duplicate_articles(tmp_path: Path) -> None:
    """两轮不同 run_id 的采集：文章数稳定（身份解析去重，而不是"跑一次加一批"）。"""
    with AcqServer() as server:
        runner = build(tmp_path, server, ["/ok.xml", "/atom.xml"])
        first = asyncio.run(runner.run())
        second = asyncio.run(runner.run())

    assert (first.ingest.new_articles, second.ingest.new_articles) == (3, 0)
    assert count(runner, "SELECT COUNT(*) FROM articles") == 3
    assert count(runner, "SELECT COUNT(*) FROM article_versions") == 3
    assert count(runner, "SELECT COUNT(*) FROM crawl_runs") == 2


# ───────────────────── BF-ID-001 的合并不许丢 ─────────────────────


def test_identity_conflicts_still_land_in_failure_categories(tmp_path: Path) -> None:
    """`977c053` 在 ``run()`` 里把 ``identity_conflicts`` 并进 ``failure_categories``：

    生命周期重写后这条合并必须仍然落到 ``crawl_runs.failure_categories``（它刻意**不**在
    ``finish_run()`` 里，因为 finish_run 只负责把现有字典写出去）。
    """
    with AcqServer() as server:
        runner = build(tmp_path, server, ["/ok.xml"])
        repository = runner.repository
        repository.sync_sources(runner.registry.all())
        assert repository.start_run("seed-run", utcnow(), configured_sources=1, enabled_sources=1)
        # 预置历史冲突：GUID `guid-1` 属一篇（无 URL），`/one` 属另一篇 —— 下一次抓取必然冲突
        seed_article(runner, "seed-run", "src-0", external_id="guid-1", title="A")
        seed_article(runner, "seed-run", "src-0", url=server.url("/one"), title="B")

        result = asyncio.run(runner.run())
        row = repository.get_run(result.report.run_id)

    assert result.ingest.identity_conflicts == {"multi_key_different_entity": 1}
    assert result.report.failure_categories["identity_conflict_multi_key_different_entity"] == 1
    assert row is not None
    assert categories(runner, result.report.run_id) == {
        "identity_conflict_multi_key_different_entity": 1
    }


# ───────────────────── 取消不是失败 ─────────────────────


def test_cancellation_finishes_the_run_as_cancelled(tmp_path: Path) -> None:
    """asyncio 取消：run 记 cancelled（不是 running、也不是 failed），然后异常继续向上抛。"""
    with AcqServer() as server:
        runner = build(tmp_path, server, ["/slow?ms=1500"])
        observed: List[Optional[Dict[str, Any]]] = []

        async def main() -> None:
            task = asyncio.ensure_future(runner.run(run_id="cancel-me"))
            await asyncio.sleep(0.2)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            observed.append(runner.repository.get_run("cancel-me"))

        asyncio.run(main())

    row = observed[0]
    assert row is not None and row["status"] == "cancelled"
    assert row["finished_at"] is not None
    assert count(runner, "SELECT COUNT(*) FROM articles") == 0


def test_clock_is_used_for_the_run_row(tmp_path: Path) -> None:
    """``started_at`` 由注入的 clock 决定（恢复阈值与"这轮什么时候开始的"同一口径）。"""
    fixed = datetime(2026, 12, 14, 8, 0, 0, tzinfo=None).astimezone()
    with AcqServer() as server:
        runner = build(tmp_path, server, ["/ok.xml"])
        runner.clock = lambda: fixed
        asyncio.run(runner.run(run_id="clocked"))
        row = runner.repository.get_run("clocked")

    assert row is not None and row["started_at"] == format_ts(fixed)
