"""P2-B Task 7：提取流水线（``apply_extraction`` / ``extract_pending`` / ``extract`` CLI）。

断言口径
--------
* **七列 + 一条 attempt**：`apply_extraction` 的回填是逐列断言的，不是"跑通了"；
* **绝不降级**：存量 `L3` 遇到 `L1` 时正文逐字段不变，但仍然留下 attempt 证据
  （``test_no_downgrade_keeps_full_content_and_records_attempt``）；
* **续跑**：同样的 ``limit`` 第二次调用必须拿到**下一批**——靠"处理过的版本变成终态"，
  没有游标表可看，所以断言落在每批的 ``version_id`` 集合与次数上；
* **单条失败不中断整批**：403 与策略拦截的 URL 同时在一批里，两条都留下自己的 ``error_reason``；
* **CLI 契约**：``--json`` 时 stdout 只有一份可解析 JSON、空批次退出 0、未知文章退出 2。
* 所有 HTTP 都打到本进程内的 ``127.0.0.1`` fixture server（``tests/acq_server.py``），不触网。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import pytest

from acq_server import AcqServer
from blogfeeds.application.knowledge_service import (
    ExtractionBatchReport,
    extract_article,
    extract_pending,
)
from blogfeeds.domain.config import Settings
from blogfeeds.domain.errors import StorageError
from blogfeeds.domain.sources import FeedSource
from blogfeeds.domain.url_policy import UrlPolicy
from blogfeeds.processing.extract import TRAFILATURA_EXTRACTOR_VERSION, ExtractionResult
from blogfeeds.storage import Database, Repository
from conftest import make_settings, run_cli, write_source

#: 显式放行 fixture server 的主机（默认策略拒绝一切回环地址，见 url_policy）
FIXTURE_POLICY = UrlPolicy(allowed_hosts=["127.0.0.1"])

#: 固定观察时间：断言里不出现"现在"，可重复
STAMP = "2026-12-11T09:00:00.000000Z"

#: 一段足够长的正文（≥ 1200 字，跨过 feed_inline 阈值）
LONG_TEXT = "这是一段完整的正文，用来验证回填的七个列。" * 60


@pytest.fixture()
def repo(tmp_path: Path) -> Repository:
    """已迁移 + 已同步一个信源的仓储（把"现在"换成固定时间戳无必要：测试不读时间列）。"""
    db = Database(tmp_path / "bf.db")
    assert db.migrate() == [1, 2, 3, 4]
    repository = Repository(db)
    repository.sync_sources(
        [FeedSource(source_id="s1", name="s1", feed_url="https://s1.invalid/feed")]
    )
    return repository


@pytest.fixture()
def settings(tmp_path: Path) -> Settings:
    return make_settings(tmp_path, BLOG_FEEDS_HTTP_TIMEOUT="5.0")


@pytest.fixture()
def acq() -> AcqServer:
    with AcqServer() as server:
        yield server


def seed_version(
    repository: Repository,
    *,
    url: Optional[str] = None,
    summary: Optional[str] = None,
    title: str = "文章",
    inline_content: Optional[str] = None,
) -> Tuple[int, int]:
    """写入一篇最小文章 + 版本，返回 ``(article_id, version_id)``（版本状态是迁移默认值）。"""
    with repository.db.transaction() as conn:
        article_id = int(
            conn.execute(
                "INSERT INTO articles(source_id, canonical_url, title, first_seen_at,"
                " last_seen_at, current_hash) VALUES ('s1', ?, ?, ?, ?, ?)",
                (url, title, STAMP, STAMP, "h-" + title),
            ).lastrowid
            or 0
        )
        version_id = int(
            conn.execute(
                "INSERT INTO article_versions(article_id, version_number, content_hash, title,"
                " url, summary, fetched_at, feed_content) VALUES (?, 1, 'h1', ?, ?, ?, ?, ?)",
                (article_id, title, url, summary, STAMP, inline_content),
            ).lastrowid
            or 0
        )
        conn.execute(
            "UPDATE articles SET current_version_id = ? WHERE article_id = ?",
            (version_id, article_id),
        )
    return article_id, version_id


def version_row(repository: Repository, version_id: int) -> Dict[str, Any]:
    row = repository.db.conn.execute(
        "SELECT * FROM article_versions WHERE version_id = ?", (version_id,)
    ).fetchone()
    assert row is not None, "版本必须存在"
    return dict(row)


def attempts(repository: Repository, version_id: int) -> List[Dict[str, Any]]:
    rows = repository.db.conn.execute(
        "SELECT * FROM extraction_attempts WHERE version_id = ? ORDER BY attempt_id",
        (version_id,),
    ).fetchall()
    return [dict(row) for row in rows]


def statuses(repository: Repository) -> List[str]:
    rows = repository.db.conn.execute(
        "SELECT extraction_status FROM article_versions ORDER BY version_id"
    ).fetchall()
    return [str(row[0]) for row in rows]


def make_result(version_id: int, **overrides: Any) -> ExtractionResult:
    """一份"已经提取成功"的结果（不经过网络：本组断言只关心落库，不关心提取算法）。"""
    fields: Dict[str, Any] = {
        "version_id": str(version_id),
        "content_text": LONG_TEXT,
        "quality": "L3_FULL_CONTENT",
        "method": "trafilatura",
        "extractor_version": TRAFILATURA_EXTRACTOR_VERSION,
        "status": "succeeded",
        "error_reason": None,
    }
    fields.update(overrides)
    return ExtractionResult(**fields)


# ─────────────────── 一、apply_extraction：七列 + attempt，幂等 ───────────────────


def test_apply_extraction_writes_seven_columns_and_is_idempotent(repo: Repository) -> None:
    _, version_id = seed_version(repo)
    before = version_row(repo, version_id)
    assert before["extraction_status"] == "not_attempted"  # 迁移默认值
    assert before["content_text"] is None

    assert repo.apply_extraction(version_id, make_result(version_id)) is True

    row = version_row(repo, version_id)
    assert row["content_text"] == LONG_TEXT
    assert row["content_quality"] == "L3_FULL_CONTENT"
    assert row["extraction_method"] == "trafilatura"
    assert row["extractor_version"] == TRAFILATURA_EXTRACTOR_VERSION
    assert row["extraction_status"] == "succeeded"
    assert row["error_reason"] is None
    assert row["content_length"] == len(LONG_TEXT)

    first_attempts = attempts(repo, version_id)
    assert len(first_attempts) == 1
    assert first_attempts[0]["quality"] == "L3_FULL_CONTENT"
    assert first_attempts[0]["status"] == "succeeded"
    assert first_attempts[0]["article_id"] == row["article_id"]
    assert first_attempts[0]["content_length"] == len(LONG_TEXT)
    # attempt 行记的是"这段正文"的指纹（不是版本指纹），用来对比两次尝试抽到的正文
    assert (
        first_attempts[0]["content_hash"] == hashlib.sha256(LONG_TEXT.encode("utf-8")).hexdigest()
    )

    # 幂等：同一份结果再应用一次，版本行逐字段不变、content_hash 不动、attempt 每次调用一行
    assert repo.apply_extraction(version_id, make_result(version_id)) is True
    assert version_row(repo, version_id) == row
    assert version_row(repo, version_id)["content_hash"] == before["content_hash"]
    assert len(attempts(repo, version_id)) == 2


def test_apply_extraction_rejects_unknown_version(repo: Repository) -> None:
    """回填无处可写时不许静默丢结果。"""
    with pytest.raises(StorageError):
        repo.apply_extraction(999999, make_result(999999))


# ─────────────────── 二、绝不降级 ───────────────────


def test_no_downgrade_keeps_full_content_and_records_attempt(repo: Repository) -> None:
    """存量 L3 全文 + 本次 L1 失败重试：正文与等级一字不动，但 attempt 如实记账。"""
    _, version_id = seed_version(repo, title="已有全文")
    assert repo.apply_extraction(version_id, make_result(version_id)) is True
    full = version_row(repo, version_id)

    degraded = make_result(
        version_id,
        content_text="订阅到的短摘要",
        quality="L1_FEED_SUMMARY",
        method="feed_inline",
        extractor_version="feed_inline@1",
        status="failed",
        error_reason="http_403",
    )
    assert repo.apply_extraction(version_id, degraded) is False

    kept = version_row(repo, version_id)
    assert kept["content_text"] == full["content_text"] == LONG_TEXT
    assert kept["content_quality"] == "L3_FULL_CONTENT"
    assert kept["content_length"] == full["content_length"]
    assert kept["extraction_status"] == "succeeded"  # 等级与状态仍是一致的一对
    assert kept["error_reason"] is None

    recorded = attempts(repo, version_id)
    assert len(recorded) == 2
    assert recorded[-1]["quality"] == "L1_FEED_SUMMARY"
    assert recorded[-1]["status"] == "failed"
    assert recorded[-1]["error_reason"] == "http_403"


def test_upgrade_from_summary_to_full_content_is_applied(repo: Repository) -> None:
    """反方向必须写进去（不降级规则不是"一次定了就锁死"）。"""
    _, version_id = seed_version(repo, title="从摘要升级")
    assert (
        repo.apply_extraction(
            version_id,
            make_result(
                version_id,
                content_text="只有摘要",
                quality="L1_FEED_SUMMARY",
                method="feed_inline",
                extractor_version="feed_inline@1",
                status="failed",
                error_reason="no_url",
            ),
        )
        is True
    )
    assert repo.apply_extraction(version_id, make_result(version_id)) is True
    row = version_row(repo, version_id)
    assert row["content_quality"] == "L3_FULL_CONTENT" and row["content_text"] == LONG_TEXT


# ─────────────────── 三、extract_pending：分批 + 可续跑 + 计数 ───────────────────


def seed_batch(repo: Repository, acq: AcqServer) -> List[int]:
    """五条覆盖降级链四个分支的版本（顺序即 ``version_id`` 升序，也就是续跑顺序）。"""
    # 中文注释：``articles`` 有 UNIQUE(source_id, canonical_url)，同一页面的两条版本靠 query 区分；
    # fixture server 只看 path，所以它们抓到的仍是同一份内容。
    version_ids = [
        seed_version(repo, url=acq.url("/post/full?a"), title="A 完整页面")[1],
        seed_version(
            repo, url=acq.url("/post/full?b"), inline_content="x" * 1500, title="B 正文随 Feed"
        )[1],
        seed_version(repo, url=acq.url("/post/403?c"), summary="短摘要", title="C 被拒")[1],
        seed_version(repo, url=acq.url("/post/short?d"), title="D 摘要页")[1],
        seed_version(repo, title="E 什么都没有")[1],
    ]
    assert version_ids == sorted(version_ids)
    return version_ids


def test_extract_pending_processes_next_batches_and_is_resumable(
    repo: Repository, settings: Settings, acq: AcqServer
) -> None:
    seed_batch(repo, acq)

    first = asyncio.run(extract_pending(repo, settings, policy=FIXTURE_POLICY, limit=2))
    assert first.processed == 2
    assert first.by_status == {"partial": 1, "succeeded": 1}
    assert first.by_quality == {"L2_PARTIAL_CONTENT": 1, "L3_FULL_CONTENT": 1}
    assert statuses(repo) == [
        "partial",
        "succeeded",
        "not_attempted",
        "not_attempted",
        "not_attempted",
    ]

    second = asyncio.run(extract_pending(repo, settings, policy=FIXTURE_POLICY, limit=2))
    assert second.processed == 2, "同样的 limit 必须处理下一批，而不是同一批"
    assert second.by_status == {"failed": 1, "partial": 1}
    assert second.by_quality == {"L1_FEED_SUMMARY": 1, "L2_PARTIAL_CONTENT": 1}
    assert statuses(repo) == ["partial", "succeeded", "failed", "partial", "not_attempted"]

    third = asyncio.run(extract_pending(repo, settings, policy=FIXTURE_POLICY, limit=2))
    assert third.processed == 1
    assert third.by_quality == {"L0_TITLE_ONLY": 1}
    # 中文注释：这一条证明"not_attempted 行的 L1 迁移默认值不是存量内容"——否则 L0 结果会被
    # 不降级规则挡在门外，该行永远停在 not_attempted，反复占用 --pending 的窗口。
    assert statuses(repo) == ["partial", "succeeded", "failed", "partial", "skipped"]

    empty = asyncio.run(extract_pending(repo, settings, policy=FIXTURE_POLICY, limit=2))
    assert empty.processed == 0 and empty.errors == 0
    assert empty.as_dict() == {
        "processed": 0,
        "by_status": {},
        "by_quality": {},
        "kept": 0,
        "errors": 0,
    }

    # B 的正文随 Feed 下发 -> 一个请求都不发；其余三条各抓一次
    assert acq.hits() == 3


def test_extract_pending_counts_no_downgrade_as_kept(
    repo: Repository, settings: Settings, acq: AcqServer
) -> None:
    """不降级在批次报告里可见：``by_quality`` 记本次结论，``kept`` 记没覆盖的那几条。"""
    article_id, version_id = seed_version(repo, title="已经是全文")
    repo.apply_extraction(version_id, make_result(version_id))

    report = asyncio.run(extract_article(repo, settings, article_id, policy=FIXTURE_POLICY))
    assert report is not None and report.processed == 1
    assert report.by_quality == {"L0_TITLE_ONLY": 1}
    assert report.kept == 1
    assert version_row(repo, version_id)["content_quality"] == "L3_FULL_CONTENT"


def test_per_item_failure_is_isolated_and_records_its_reason(
    repo: Repository, settings: Settings, acq: AcqServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """403 / 策略拦截同在一批：各记自己的原因；回填抛异常只隔离那一条。"""
    _, rejected = seed_version(
        repo, url=acq.url("/post/403?x"), summary="订阅到的摘要", title="403"
    )
    _, blocked = seed_version(
        repo, url="http://169.254.169.254/latest/meta-data", title="云元数据地址"
    )
    _, broken = seed_version(repo, url=acq.url("/post/full?broken"), title="回填会炸")
    _, healthy = seed_version(repo, url=acq.url("/post/full?ok"), title="正常")

    original = repo.apply_extraction

    def flaky(version_id: int, result: ExtractionResult) -> bool:
        if version_id == broken:
            raise StorageError("模拟写库失败")
        return original(version_id, result)

    monkeypatch.setattr(repo, "apply_extraction", flaky)

    report = asyncio.run(extract_pending(repo, settings, policy=FIXTURE_POLICY))

    assert report.processed == 3 and report.errors == 1
    assert version_row(repo, rejected)["extraction_status"] == "failed"
    assert version_row(repo, rejected)["error_reason"] == "http_403"
    assert version_row(repo, rejected)["content_text"] == "订阅到的摘要"
    assert version_row(repo, blocked)["extraction_status"] == "skipped"
    assert version_row(repo, blocked)["error_reason"] == "cloud_metadata_host"
    assert version_row(repo, healthy)["extraction_status"] == "partial"
    # 回填失败的那条仍是 not_attempted：下一轮 --pending 会重试它，不需要人工介入
    assert version_row(repo, broken)["extraction_status"] == "not_attempted"
    assert attempts(repo, broken) == []


# ─────────────────── 四、终态不被重提，除非显式点名 ───────────────────


def test_terminal_version_is_not_reprocessed_unless_explicitly_asked(
    repo: Repository, settings: Settings, acq: AcqServer
) -> None:
    article_id, version_id = seed_version(repo, url=acq.url("/post/full"), title="只提一次")
    asyncio.run(extract_pending(repo, settings, policy=FIXTURE_POLICY))
    assert len(attempts(repo, version_id)) == 1

    again = asyncio.run(extract_pending(repo, settings, policy=FIXTURE_POLICY))
    assert again.processed == 0 and len(attempts(repo, version_id)) == 1

    explicit = asyncio.run(extract_article(repo, settings, article_id, policy=FIXTURE_POLICY))
    assert explicit is not None and explicit.processed == 1
    assert len(attempts(repo, version_id)) == 2


def test_extract_article_returns_none_for_unknown_article(
    repo: Repository, settings: Settings
) -> None:
    assert asyncio.run(extract_article(repo, settings, 987654, policy=FIXTURE_POLICY)) is None


def test_report_serialisation_is_stable() -> None:
    """``--json`` 的字段形状是契约：键固定、排序稳定。"""
    report = ExtractionBatchReport(by_status={"succeeded": 2, "failed": 1}, by_quality={})
    assert report.processed == 3
    assert list(report.as_dict()) == ["processed", "by_status", "by_quality", "kept", "errors"]
    assert isinstance(report.as_dict()["by_status"], dict)


# ─────────────────── 五、CLI 契约（子进程，真实入口） ───────────────────


def seed_cli_repo(base: Path, acq: AcqServer) -> Tuple[int, int]:
    """在 ``base`` 下建库并写入一篇指向 fixture 文章页的文章（CLI 会自己打开同一个库）。"""
    (base / "data").mkdir(parents=True, exist_ok=True)
    db = Database(base / "data" / "blogfeeds.db")
    assert db.migrate() == [1, 2, 3, 4]
    try:
        repository = Repository(db)
        repository.sync_sources(
            [FeedSource(source_id="s1", name="s1", feed_url="https://s1.invalid/feed")]
        )
        return seed_version(repository, url=acq.url("/post/full"), title="CLI 文章")
    finally:
        db.close()


def test_cli_extract_pending_json_contract_and_empty_batch(tmp_path: Path, acq: AcqServer) -> None:
    base = tmp_path / "repo"
    base.mkdir()
    seed_cli_repo(base, acq)

    pending = run_cli(["extract", "--pending", "--json", "--allow-private-networks"], base)
    assert pending.returncode == 0, pending.stderr
    payload = json.loads(pending.stdout)  # stdout 只有 JSON（日志在 stderr）
    assert set(payload) == {"ok", "processed", "by_status", "by_quality", "kept", "errors"}
    assert payload["ok"] is True
    assert payload["processed"] == 1
    assert payload["by_status"] == {"partial": 1}
    assert payload["by_quality"] == {"L2_PARTIAL_CONTENT": 1}
    assert payload["errors"] == 0

    empty = run_cli(["extract", "--pending", "--json", "--allow-private-networks"], base)
    assert empty.returncode == 0, "空批次是成功，不是错误"
    assert json.loads(empty.stdout)["processed"] == 0


def test_cli_extract_article_and_usage_errors(tmp_path: Path, acq: AcqServer) -> None:
    base = tmp_path / "repo"
    base.mkdir()
    article_id, _version_id = seed_cli_repo(base, acq)

    article = run_cli(
        ["extract", "--article", str(article_id), "--json", "--allow-private-networks"], base
    )
    assert article.returncode == 0, article.stderr
    payload = json.loads(article.stdout)
    assert payload["by_status"] == {"partial": 1}
    assert payload["by_quality"] == {"L2_PARTIAL_CONTENT": 1}

    repeated = run_cli(
        ["extract", "--article", str(article_id), "--json", "--allow-private-networks"], base
    )
    assert repeated.returncode == 0
    assert json.loads(repeated.stdout)["processed"] == 1  # 显式点名 = 再来一次

    missing = run_cli(["extract", "--article", "987654", "--json"], base)
    assert missing.returncode == 2, "未知文章是用法错误（与 runs show 同口径）"
    assert json.loads(missing.stdout)["error"] == "article_not_found"

    neither = run_cli(["extract", "--json"], base)
    assert neither.returncode == 2, "既没有 --pending 也没有 --article 必须被拒绝"


def test_cli_fetch_extract_runs_extraction_for_versions_just_ingested(tmp_path: Path) -> None:
    """``fetch --extract`` 只提本轮入库的版本（历史积压留给 ``extract --pending``）。"""
    with AcqServer() as server:
        base = tmp_path / "repo"
        base.mkdir()
        write_source(base, "fixture-a.com", server.url("/ok.xml"))
        migrated = run_cli(["sources", "migrate", "--write", "--allow-private-networks"], base)
        assert migrated.returncode == 0, migrated.stderr

        fetched = run_cli(["fetch", "--extract", "--json", "--allow-private-networks"], base)
        payload = json.loads(fetched.stdout)
        assert payload["ingest"]["new_articles"] == 2
        # 条目没有 summary、link 指向 fixture 的 404：结论是 skipped + http_404，但仍落库
        assert payload["extraction"]["processed"] == 2
        assert payload["extraction"]["by_status"] == {"skipped": 2}
        assert payload["database"]["integrity"] == "ok"

        plain = run_cli(["fetch", "--json", "--allow-private-networks"], base)
        assert "extraction" not in json.loads(plain.stdout), "不带 --extract 时不该顺手提取"
