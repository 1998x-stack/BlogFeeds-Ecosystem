"""G35：既无 GUID 也无链接的条目（只有标题）不得产生不稳定文章（P2-B Task 2）。

修复前的实测（``git check-ignore`` 无关，见 ``docs/evidence/P2/knowledge-evaluation.md``）：
同一份只有标题的 Feed 连抓三轮 -> ``articles`` = 3、``article_identities`` = 0、``canonical_url``
全为 NULL。原因是 ``articles`` 的 ``UNIQUE (source_id, canonical_url)`` 在 SQLite 里把多个 NULL
视为互不相同，而旧实现两个身份键都不命中时无条件 ``INSERT``。

修复后的契约：

* 身份只来自 ``external_id`` 或可用 URL；两者都缺 -> :class:`IncompleteIdentityError`，
  :meth:`Repository.ingest_source` 逐条跳过并计为 ``skipped_no_identity``；
* 跳过的条目**一行都不写**（不建文章/版本/观察），也不按标题判重；
* 同源其余条目照常入库；计数进 ``crawl_runs.failure_categories`` 与运行报告；
* 存量（修复前已经写进去的不稳定行）由 :meth:`Repository.audit_identity` 只读审计。
"""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Tuple

import pytest

from acq_server import AcqServer
from blogfeeds.acquisition.normalize import ArticleCandidate
from blogfeeds.acquisition.service import AcquisitionPolicy
from blogfeeds.application.fetch_service import IngestionRunner
from blogfeeds.domain.config import Settings
from blogfeeds.domain.errors import IncompleteIdentityError
from blogfeeds.domain.identity import SKIPPED_NO_IDENTITY, resolve_identity_keys
from blogfeeds.domain.sources import FeedSource, SourceRegistry
from blogfeeds.domain.url_policy import UrlPolicy
from blogfeeds.storage import Database, Repository
from blogfeeds.storage.database import format_ts
from conftest import run_cli

CLOCK = datetime(2026, 12, 11, 9, 0, tzinfo=timezone.utc)
STAMP = format_ts(CLOCK)

#: "不许被写坏"的断言范围（审计是只读的，这些表在审计前后必须逐行相同）
SNAPSHOT_TABLES = ("articles", "article_identities", "article_versions", "article_observations")


def cand(**kwargs: Any) -> ArticleCandidate:
    """构造候选文章；身份字段（``external_id`` / ``url``）由用例显式给出。"""
    fields: Dict[str, Any] = {
        "source_id": "s1",
        "title": "Title",
        "discovered_at": CLOCK,
        "summary": "body",
    }
    fields.update(kwargs)
    return ArticleCandidate(**fields)


def snapshot(repository: Repository) -> Dict[str, List[Tuple[Any, ...]]]:
    """逐表全量快照（行数 + 行内容），用于证明"一个字节都没改"。"""
    return {
        table: [
            tuple(row)
            for row in repository.db.conn.execute("SELECT * FROM %s ORDER BY 1" % table).fetchall()
        ]
        for table in SNAPSHOT_TABLES
    }


@pytest.fixture()
def repo(tmp_path: Path) -> Repository:
    db = Database(tmp_path / "bf.db")
    db.migrate()
    repository = Repository(db)
    repository.sync_sources(
        [FeedSource(source_id="s1", name="s1", feed_url="https://s1.invalid/feed")]
    )
    for run_id in ("run-1", "run-2", "run-3"):
        repository.start_run(run_id, CLOCK, configured_sources=1, enabled_sources=1)
    return repository


# ───────────────────────── 身份规则（纯函数） ─────────────────────────


def test_title_only_entry_has_no_identity_key() -> None:
    with pytest.raises(IncompleteIdentityError):
        resolve_identity_keys(external_id=None, url=None)
    with pytest.raises(IncompleteIdentityError):
        # 空白 GUID 与占位链接（RSS 缺失 link 时 feedparser 会给出 "#"）都不是身份
        resolve_identity_keys(external_id="   ", url="#")


def test_guid_is_kept_as_identity_and_never_turned_into_a_url() -> None:
    """GUID 是身份，但不是 URL：不得拼成 ``canonical_url``，也不得被丢弃。"""
    keys = resolve_identity_keys(external_id="tag:blogger.com,1999:blog-1.post-2", url=None)
    assert keys.external_id == "tag:blogger.com,1999:blog-1.post-2"
    assert keys.canonical_url is None


# ───────────────────────── G35 复现与修复 ─────────────────────────


def test_three_runs_of_a_title_only_entry_create_no_articles(repo: Repository) -> None:
    """G35 回归：修复前这里会是 3 篇文章（同一标题、``canonical_url`` 全 NULL）。"""
    title_only = cand(title="只有标题", external_id=None, url=None)
    summaries = []
    for run_id in ("run-1", "run-2", "run-3"):
        summaries.append(repo.ingest_source(run_id, "s1", [title_only]))

    assert [s.skipped_no_identity for s in summaries] == [1, 1, 1]
    assert [s.new_articles for s in summaries] == [0, 0, 0]
    assert repo.db.table_counts()["articles"] == 0
    assert repo.db.table_counts()["article_identities"] == 0
    assert repo.db.table_counts()["article_versions"] == 0
    assert repo.db.table_counts()["article_observations"] == 0


def test_skip_is_counted_in_the_run_row_and_other_entries_are_ingested(
    repo: Repository,
) -> None:
    """同源一条跳过、一条正常：正常那条照常入库，跳过只留计数证据。"""
    summary = repo.ingest_source(
        "run-1",
        "s1",
        [
            cand(title="只有标题", external_id=None, url=None),
            cand(title="正常", external_id="guid-1", url="https://e.com/a"),
        ],
    )

    assert (summary.new_articles, summary.skipped_no_identity) == (1, 1)
    assert repo.db.table_counts()["articles"] == 1
    assert repo.db.table_counts()["article_identities"] == 2  # external_id + url
    run_row = repo.get_run("run-1")
    assert run_row is not None
    assert json.loads(str(run_row["failure_categories"])) == {SKIPPED_NO_IDENTITY: 1}


def test_skip_leaves_structured_evidence(
    repo: Repository, caplog: pytest.LogCaptureFixture
) -> None:
    """跳过的条目写不了 observation（无 article_id），证据靠计数 + 结构化日志。"""
    with caplog.at_level(logging.WARNING, logger="blogfeeds"):
        repo.ingest_source("run-1", "s1", [cand(title="只有标题", external_id=None, url=None)])

    records = [r for r in caplog.records if r.getMessage() == "ingest.skipped_no_identity"]
    assert len(records) == 1
    assert records[0].run_id == "run-1"  # type: ignore[attr-defined]
    assert records[0].source_id == "s1"  # type: ignore[attr-defined]
    assert records[0].title == "只有标题"  # type: ignore[attr-defined]
    assert records[0].reason == "missing_external_id_and_url"  # type: ignore[attr-defined]


def test_skipped_entry_does_not_disturb_an_existing_article(repo: Repository) -> None:
    """跳过不得改坏同源已有文章（不覆盖 canonical_url、不加别名、不建版本）。"""
    repo.ingest_source("run-1", "s1", [cand(external_id="guid-1", url="https://e.com/a")])
    before = snapshot(repo)
    summary = repo.ingest_source("run-2", "s1", [cand(title="Title", external_id=None, url=None)])
    assert summary.skipped_no_identity == 1
    assert snapshot(repo) == before


# ───────────────────────── 整轮运行报告 ─────────────────────────


def build_runner(tmp_path: Path, server: AcqServer, paths: List[str]) -> IngestionRunner:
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
    )


def test_run_report_shows_skipped_no_identity_and_articles_stay_stable(tmp_path: Path) -> None:
    """整轮证据：跳过计数进 ``failure_categories``（报告 + crawl_runs），文章数两轮不变。"""
    with AcqServer() as server:
        runner = build_runner(tmp_path, server, ["/title-only.xml"])
        first = asyncio.run(runner.run())
        second = asyncio.run(runner.run())
        counts_after_two_runs = runner.db.table_counts()
        run_row = runner.repository.get_run(second.report.run_id)

    assert first.ingest.skipped_no_identity == 2  # "Only Title A"/"Only Title B"
    assert first.ingest.new_articles == 1  # "Has Link" 照常入库
    assert second.ingest.skipped_no_identity == 2
    assert second.ingest.new_articles == 0
    assert first.report.failure_categories == {SKIPPED_NO_IDENTITY: 2}
    assert second.report.failure_categories == {SKIPPED_NO_IDENTITY: 2}
    # 源本身是成功的：跳过的条目不是源级失败，退出码不应因此变 4/5
    assert (second.report.successful_sources, second.report.failed_sources) == (1, 0)
    assert counts_after_two_runs["articles"] == 1
    assert run_row is not None
    assert json.loads(str(run_row["failure_categories"])) == {SKIPPED_NO_IDENTITY: 2}


# ───────────────────────── 存量只读审计 ─────────────────────────


def seed_unstable_rows(repository: Repository, count: int = 3) -> None:
    """用显式 SQL 造出"修复前才能写出来"的不稳定行（当前代码已不可能产生）。"""
    with repository.db.transaction() as conn:
        for index in range(count):
            conn.execute(
                "INSERT INTO articles(source_id, canonical_url, title, first_seen_at,"
                " last_seen_at, current_hash) VALUES ('s1', NULL, ?, ?, ?, '')",
                ("只有标题 %d" % index, STAMP, STAMP),
            )


def test_audit_reports_existing_unstable_rows_without_mutating(repo: Repository) -> None:
    seed_unstable_rows(repo)
    repo.ingest_source("run-1", "s1", [cand(external_id="guid-1", url="https://e.com/a")])
    before = snapshot(repo)

    audit = repo.audit_identity()

    assert audit["read_only"] is True
    assert audit["total_articles"] == 4
    assert audit["unstable_articles"] == 3
    assert audit["by_source"] == [{"source_id": "s1", "unstable_articles": 3}]
    assert [sample["article_id"] for sample in audit["samples"]] == [1, 2, 3]
    assert all(sample["canonical_url"] is None for sample in audit["samples"])
    assert snapshot(repo) == before, "审计必须只读：不删、不合并、不改写"


@pytest.mark.parametrize("limit", [0, 1, 2])
def test_audit_samples_respect_limit_but_counts_do_not(repo: Repository, limit: int) -> None:
    seed_unstable_rows(repo, 3)
    audit = repo.audit_identity(limit=limit)
    assert len(audit["samples"]) == min(limit, 3)
    assert audit["unstable_articles"] == 3


def test_audit_ignores_rows_resolvable_by_any_identity_key(repo: Repository) -> None:
    """有 external_id 别名 / url 别名 / canonical_url 的行都是稳定的，不算存量。"""
    repo.ingest_source("run-1", "s1", [cand(external_id="guid-1", url="https://e.com/a")])
    with repo.db.transaction() as conn:
        cursor = conn.execute(
            "INSERT INTO articles(source_id, canonical_url, title, first_seen_at, last_seen_at,"
            " current_hash) VALUES ('s1', NULL, '只有 GUID', ?, ?, '')",
            (STAMP, STAMP),
        )
        conn.execute(
            "INSERT INTO article_identities(article_id, source_id, identity_type, identity_value,"
            " created_at) VALUES (?, 's1', 'external_id', 'guid-2', ?)",
            (cursor.lastrowid, STAMP),
        )
    audit = repo.audit_identity()
    assert audit["unstable_articles"] == 0
    assert audit["samples"] == []


def test_audit_identity_cli_emits_json_and_mutates_nothing(tmp_path: Path) -> None:
    base = tmp_path / "audit-repo"
    (base / "data").mkdir(parents=True)
    db = Database(base / "data" / "blogfeeds.db")
    db.migrate()
    repository = Repository(db)
    repository.sync_sources(
        [FeedSource(source_id="s1", name="s1", feed_url="https://s1.invalid/feed")]
    )
    seed_unstable_rows(repository)
    before = snapshot(repository)
    db.close()

    result = run_cli(["articles", "audit-identity", "--json"], base)

    assert result.returncode == 0, result.stderr
    payload = json.loads(result.stdout)
    assert payload["ok"] is True
    assert payload["read_only"] is True
    assert payload["unstable_articles"] == 3
    assert len(payload["samples"]) == 3
    reopened = Database(base / "data" / "blogfeeds.db")
    assert snapshot(Repository(reopened)) == before
    reopened.close()
