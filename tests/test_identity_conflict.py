"""BF-ID-001：文章身份多键冲突 —— 不覆盖、不合并、保留可查证据。

判定表（与 ``Repository._resolve_article`` 的 docstring 逐行一致；`E` = `external_id`
别名命中，`U` = `url` 别名命中，`C` = 历史 `articles.canonical_url` 兜底命中）：

| `|E ∪ U ∪ C|` | 可观察条件 | 结果 |
|---|---|---|
| 0 | — | 新建文章（`is_new=True`） |
| 1 | — | 复用该文章，并把本次观察到的身份键补成别名 |
| ≥2 | `E`、`U` 命中不同文章，且 `E` 那篇**已持有另一个 URL** | `external_id_reuse` |
| ≥2 | `E`、`U` 命中不同文章，且 `E` 那篇**一个 URL 都没有** | `multi_key_different_entity` |
| ≥2 | `C` 命中 `E ∪ U` 之外的文章，且 `E` 非空 | `canonical_url_conflict` |
| ≥2 | `C` 命中 `E ∪ U` 之外的文章，且 `E` 为空（只有 `U` 与 `C` 打架） | `url_alias_collision` |

后两行描述的是**已存在的历史冲突库**：`articles.canonical_url` 是某篇文章的证据，但同一个
URL 的别名行挂在另一篇身上（旧代码逐键 `break` + `ON CONFLICT DO NOTHING` 能写出这种形状）。
这些用例用显式 SQL 构造该形状，因为当前代码已不可能再写出来。
"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import pytest

from acq_server import AcqServer
from blogfeeds.acquisition.normalize import ArticleCandidate
from blogfeeds.acquisition.service import AcquisitionPolicy
from blogfeeds.application.fetch_service import IngestionRunner
from blogfeeds.domain.config import Settings
from blogfeeds.domain.sources import FeedSource, SourceRegistry
from blogfeeds.domain.url_policy import UrlPolicy
from blogfeeds.storage import Database, RawObjectStore, Repository
from blogfeeds.storage.database import format_ts
from blogfeeds.storage.repository import IdentityConflictKind

CLOCK = datetime(2026, 12, 11, 9, 0, tzinfo=timezone.utc)
STAMP = format_ts(CLOCK)

#: 参与"不许被写坏"断言的表（顺序固定，便于快照对比时读 diff）
SNAPSHOT_TABLES = ("articles", "article_identities", "article_versions")


class _RunFields:
    """`Repository.start_run` 只读这两个字段；刻意不带 ``run_id`` 以免与参数冲突。"""

    configured_sources = 1
    enabled_sources = 1


def seed_run(repository: Repository, run_id: str) -> None:
    repository.start_run(run_id, CLOCK, _RunFields())


def cand(source_id: str = "s1", **kwargs: Any) -> ArticleCandidate:
    """构造候选文章；身份字段（``external_id`` / ``url``）由用例显式给出。"""
    fields: Dict[str, Any] = {
        "source_id": source_id,
        "title": "Title",
        "discovered_at": CLOCK,
        "summary": "body",
    }
    fields.update(kwargs)
    return ArticleCandidate(**fields)


@pytest.fixture()
def repo(tmp_path: Path) -> Repository:
    db = Database(tmp_path / "bf.db")
    db.migrate()
    repository = Repository(db)
    repository.sync_sources(
        [FeedSource(source_id="s1", name="s1", feed_url="https://s1.invalid/feed")]
    )
    seed_run(repository, "run-1")
    return repository


@pytest.fixture()
def repo_two_sources(tmp_path: Path) -> Repository:
    db = Database(tmp_path / "bf.db")
    db.migrate()
    repository = Repository(db)
    repository.sync_sources(
        [
            FeedSource(source_id="s1", name="s1", feed_url="https://s1.invalid/feed"),
            FeedSource(source_id="s2", name="s2", feed_url="https://s2.invalid/feed"),
        ]
    )
    seed_run(repository, "run-1")
    return repository


# ───────────────────────── 观测工具 ─────────────────────────


def snapshot(repository: Repository) -> Dict[str, List[Tuple[Any, ...]]]:
    """`articles` / `article_identities` / `article_versions` 三表全量快照。"""
    conn = repository.db.conn
    return {
        table: [
            tuple(row)
            for row in conn.execute("SELECT * FROM %s ORDER BY 1, 2, 3" % table).fetchall()
        ]
        for table in SNAPSHOT_TABLES
    }


def owners(repository: Repository, identity_type: str) -> Dict[str, int]:
    """某种身份键 -> 它现在挂在哪个 ``article_id`` 上。"""
    rows = repository.db.conn.execute(
        "SELECT identity_value, article_id FROM article_identities"
        " WHERE identity_type = ? ORDER BY identity_value",
        (identity_type,),
    ).fetchall()
    return {str(row[0]): int(row[1]) for row in rows}


def url_owner(repository: Repository, url: str) -> Optional[int]:
    return owners(repository, "url").get(url)


def owner_in_source(
    repository: Repository, source_id: str, identity_type: str, identity_value: str
) -> Optional[int]:
    """按完整主键（含 ``source_id``）查身份键归属；跨源比较必须用这个。"""
    row = repository.db.conn.execute(
        "SELECT article_id FROM article_identities"
        " WHERE source_id = ? AND identity_type = ? AND identity_value = ?",
        (source_id, identity_type, identity_value),
    ).fetchone()
    return None if row is None else int(row[0])


def count(repository: Repository, table: str) -> int:
    return int(repository.db.conn.execute("SELECT COUNT(*) FROM %s" % table).fetchone()[0])


def failure_categories(repository: Repository, run_id: str) -> Dict[str, Any]:
    """读取 `crawl_runs.failure_categories`（落库后的证据，不是内存里的计数）。"""
    row = repository.get_run(run_id)
    assert row is not None, "run %s 未落库" % run_id
    return json.loads(str(row["failure_categories"]))


def version_article_ids(repository: Repository, article_id: int) -> List[int]:
    return [int(row["article_id"]) for row in repository.article_versions(article_id)]


def insert_legacy_article(
    repository: Repository,
    canonical_url: Optional[str],
    title: str,
    identities: Tuple[Tuple[str, str], ...] = (),
) -> int:
    """直接写一条"旧代码留下的"文章行（含它在身份表里的行）。

    仅用于构造当前代码已经写不出来的历史冲突形状；正常入库一律走 ``ingest_source``。
    """
    with repository.db.transaction() as conn:
        cursor = conn.execute(
            "INSERT INTO articles(source_id, canonical_url, title, first_seen_at, last_seen_at,"
            " current_hash) VALUES ('s1', ?, ?, ?, ?, '')",
            (canonical_url, title, STAMP, STAMP),
        )
        article_id = int(cursor.lastrowid or 0)
        for identity_type, identity_value in identities:
            conn.execute(
                "INSERT INTO article_identities(article_id, source_id, identity_type,"
                " identity_value, created_at) VALUES (?, 's1', ?, ?, ?)",
                (article_id, identity_type, identity_value, STAMP),
            )
    return article_id


# ───────────────────────── 不是冲突：复用 + 补别名 ─────────────────────────


def test_guid_unchanged_url_changed_reuses_article_and_adds_alias(repo: Repository) -> None:
    """GUID 不变、URL 变：同一篇文章；URL 进内容指纹，所以这是**新版本**而非新文章。"""
    repo.ingest_source(
        "run-1", "s1", [cand(external_id="guid-1", url="https://e.com/a", summary="v1")]
    )
    seed_run(repo, "run-2")
    second = repo.ingest_source(
        "run-2", "s1", [cand(external_id="guid-1", url="https://e.com/a2", summary="v1")]
    )

    assert second.identity_conflicts == {}
    assert count(repo, "articles") == 1
    assert owners(repo, "url") == {"https://e.com/a": 1, "https://e.com/a2": 1}
    assert owners(repo, "external_id") == {"guid-1": 1}
    assert [v["version_number"] for v in repo.article_versions(1)] == [1, 2]
    assert version_article_ids(repo, 1) == [1, 1]
    assert (second.new_articles, second.updated_articles) == (0, 1)


def test_url_unchanged_guid_changed_reuses_article_and_adds_alias(repo: Repository) -> None:
    """URL 不变、GUID 变：仍是一篇（URL 别名先命中）；仅补 `external_id` 别名，不算内容变化。"""
    repo.ingest_source(
        "run-1", "s1", [cand(external_id="guid-1", url="https://e.com/a", summary="v1")]
    )
    seed_run(repo, "run-2")
    second = repo.ingest_source(
        "run-2", "s1", [cand(external_id="guid-2", url="https://e.com/a", summary="v1")]
    )

    assert second.identity_conflicts == {}
    assert count(repo, "articles") == 1
    assert owners(repo, "external_id") == {"guid-1": 1, "guid-2": 1}
    assert count(repo, "article_versions") == 1  # 指纹不含 external_id
    assert (second.new_articles, second.updated_articles, second.unchanged_articles) == (0, 0, 1)


def test_same_title_different_article_is_not_merged(repo: Repository) -> None:
    """标题从不参与身份判定：同名不同键 → 两篇文章。"""
    repo.ingest_source("run-1", "s1", [cand(external_id="g1", url="https://e.com/1", title="同名")])
    seed_run(repo, "run-2")
    second = repo.ingest_source(
        "run-2", "s1", [cand(external_id="g2", url="https://e.com/2", title="同名")]
    )

    assert second.identity_conflicts == {}
    assert count(repo, "articles") == 2
    assert count(repo, "article_versions") == 2


def test_cross_source_republication_keeps_two_articles(repo_two_sources: Repository) -> None:
    """G28：身份是信源作用域的，跨源转载保留两条，且不算冲突。"""
    first = repo_two_sources.ingest_source(
        "run-1", "s1", [cand(external_id="guid-1", url="https://e.com/same")]
    )
    second = repo_two_sources.ingest_source(
        "run-1", "s2", [cand(source_id="s2", external_id="guid-1", url="https://e.com/same")]
    )

    assert first.identity_conflicts == {}
    assert second.identity_conflicts == {}
    assert count(repo_two_sources, "articles") == 2
    # 两个源各自持有同一个键：身份主键含 source_id，所以它们互不可见
    assert owner_in_source(repo_two_sources, "s1", "url", "https://e.com/same") == 1
    assert owner_in_source(repo_two_sources, "s2", "url", "https://e.com/same") == 2
    assert owner_in_source(repo_two_sources, "s1", "external_id", "guid-1") == 1
    assert owner_in_source(repo_two_sources, "s2", "external_id", "guid-1") == 2


# ───────────────────────── 冲突：一个键一篇，一篇都不许动 ─────────────────────────


def test_guid_and_url_pointing_at_different_articles_is_a_conflict(repo: Repository) -> None:
    """核心缺陷：`external_id` 指 A、`url` 指 B —— 既不覆盖、也不删除任何一篇。"""
    repo.ingest_source(
        "run-1",
        "s1",
        [cand(external_id="guid-A", title="A", summary="a")],  # 无 URL 的 A
    )
    seed_run(repo, "run-2")
    repo.ingest_source("run-2", "s1", [cand(url="https://e.com/b", title="B", summary="b")])
    assert (owners(repo, "external_id"), owners(repo, "url")) == (
        {"guid-A": 1},
        {"https://e.com/b": 2},
    )

    before = snapshot(repo)
    seed_run(repo, "run-3")
    third = repo.ingest_source(
        "run-3", "s1", [cand(external_id="guid-A", url="https://e.com/b", title="A", summary="a")]
    )

    assert third.identity_conflicts == {IdentityConflictKind.MULTI_KEY_DIFFERENT_ENTITY.value: 1}
    assert snapshot(repo) == before, "冲突条目不得新增/改写/删除任何一行"
    assert (third.new_articles, third.updated_articles, third.unchanged_articles) == (0, 0, 0)
    assert third.new_observations == 0
    assert url_owner(repo, "https://e.com/b") == 2
    assert failure_categories(repo, "run-3") == {"identity_conflict_multi_key_different_entity": 1}


def test_external_id_reuse_across_urls_is_a_conflict(repo: Repository) -> None:
    """GUID 复用：guid 已属 A（它自己那份 URL 是 `/a`），新条目却带着 B 的 URL `/b`。"""
    repo.ingest_source(
        "run-1", "s1", [cand(external_id="guid-G", url="https://e.com/a", title="A", summary="a")]
    )
    seed_run(repo, "run-2")
    repo.ingest_source("run-2", "s1", [cand(url="https://e.com/b", title="B", summary="b")])
    assert owners(repo, "url") == {"https://e.com/a": 1, "https://e.com/b": 2}

    before = snapshot(repo)
    seed_run(repo, "run-3")
    third = repo.ingest_source(
        "run-3", "s1", [cand(external_id="guid-G", url="https://e.com/b", title="A", summary="a")]
    )

    assert third.identity_conflicts == {IdentityConflictKind.EXTERNAL_ID_REUSE.value: 1}
    assert snapshot(repo) == before
    assert url_owner(repo, "https://e.com/b") == 2
    assert owners(repo, "external_id") == {"guid-G": 1}
    assert failure_categories(repo, "run-3") == {"identity_conflict_external_id_reuse": 1}


def test_url_alias_collision_is_a_conflict(repo: Repository) -> None:
    """URL 别名已属 B，而同一 URL 又是 A 的历史 `canonical_url`（旧代码 COALESCE 的形状）。"""
    a = insert_legacy_article(repo, "https://e.com/b", "A", (("external_id", "guid-A"),))
    b = insert_legacy_article(repo, "https://e.com/legacy-b", "B", (("url", "https://e.com/b"),))
    assert (a, b) == (1, 2)

    before = snapshot(repo)
    seed_run(repo, "run-2")
    # 本次没有 external_id，只有 URL：只能从"URL 别名"与"历史 canonical_url"里读出两篇
    second = repo.ingest_source(
        "run-2", "s1", [cand(url="https://e.com/b", title="A", summary="a")]
    )

    assert second.identity_conflicts == {IdentityConflictKind.URL_ALIAS_COLLISION.value: 1}
    assert snapshot(repo) == before
    assert url_owner(repo, "https://e.com/b") == 2, "URL 别名不得改挂到 A 身上"
    assert failure_categories(repo, "run-2") == {"identity_conflict_url_alias_collision": 1}


def test_canonical_url_conflict_is_a_conflict(repo: Repository) -> None:
    """历史 `canonical_url` 兜底命中第三篇：`external_id` 指 A，`canonical_url` 指 C。"""
    repo.ingest_source("run-1", "s1", [cand(external_id="guid-A", title="A", summary="a")])
    legacy = insert_legacy_article(
        repo, "https://e.com/target", "Legacy", (("url", "https://e.com/legacy-old"),)
    )
    assert legacy == 2
    assert url_owner(repo, "https://e.com/target") is None  # 该 URL 没有任何别名行

    before = snapshot(repo)
    seed_run(repo, "run-2")
    second = repo.ingest_source(
        "run-2", "s1", [cand(external_id="guid-A", url="https://e.com/target", title="A")]
    )

    assert second.identity_conflicts == {IdentityConflictKind.CANONICAL_URL_CONFLICT.value: 1}
    assert snapshot(repo) == before
    assert failure_categories(repo, "run-2") == {"identity_conflict_canonical_url_conflict": 1}


# ───────────────────────── 冲突不污染本轮 ─────────────────────────


def test_conflict_does_not_stop_the_rest_of_the_source(repo: Repository) -> None:
    """一个条目冲突，同源其余条目照常入库（"不得污染整轮"的单元级证明）。"""
    repo.ingest_source("run-1", "s1", [cand(external_id="guid-A", title="A", summary="a")])
    seed_run(repo, "run-2")
    repo.ingest_source("run-2", "s1", [cand(url="https://e.com/b", title="B", summary="b")])

    seed_run(repo, "run-3")
    third = repo.ingest_source(
        "run-3",
        "s1",
        [
            cand(external_id="guid-A", url="https://e.com/b", title="A", summary="a"),  # 冲突
            cand(external_id="g-new", url="https://e.com/n", title="N", summary="n"),  # 正常
        ],
    )

    assert third.identity_conflicts == {IdentityConflictKind.MULTI_KEY_DIFFERENT_ENTITY.value: 1}
    assert third.new_articles == 1
    assert count(repo, "articles") == 3
    assert url_owner(repo, "https://e.com/n") == 3
    assert count(repo, "article_versions") == 3


def test_conflict_in_one_source_does_not_block_the_other_source(
    repo_two_sources: Repository,
) -> None:
    """同一轮里 s1 冲突、s2 必须照常入库。"""
    repo = repo_two_sources
    repo.ingest_source("run-1", "s1", [cand(external_id="guid-A", title="A", summary="a")])
    seed_run(repo, "run-2")
    repo.ingest_source("run-2", "s1", [cand(url="https://e.com/b", title="B", summary="b")])

    seed_run(repo, "run-3")
    conflicted = repo.ingest_source(
        "run-3", "s1", [cand(external_id="guid-A", url="https://e.com/b", title="A", summary="a")]
    )
    other = repo.ingest_source(
        "run-3", "s2", [cand(source_id="s2", external_id="guid-A", url="https://e.com/b")]
    )

    assert conflicted.identity_conflicts != {}
    assert other.identity_conflicts == {}
    assert other.new_articles == 1
    assert count(repo, "articles") == 3
    assert owner_in_source(repo, "s1", "url", "https://e.com/b") == 2
    assert owner_in_source(repo, "s2", "url", "https://e.com/b") == 3


# ───────────────────────── 证据：解析结果与落库记录 ─────────────────────────


def test_resolution_returns_typed_conflict_evidence_without_writing(repo: Repository) -> None:
    """`_resolve_article` 在**任何写操作之前**返回可判读的冲突证据。"""
    repo.ingest_source("run-1", "s1", [cand(external_id="guid-A", title="A", summary="a")])
    seed_run(repo, "run-2")
    repo.ingest_source("run-2", "s1", [cand(url="https://e.com/b", title="B", summary="b")])
    before = snapshot(repo)

    with repo.db.transaction() as conn:
        resolution = repo._resolve_article(
            conn,
            "s1",
            cand(external_id="guid-A", url="https://e.com/b", title="A", summary="a"),
            STAMP,
        )

    conflict = resolution.conflict
    assert resolution.article_id is None, "冲突时调用方必须拿到 None 并跳过"
    assert resolution.is_new is False
    assert conflict is not None
    assert conflict.kind is IdentityConflictKind.MULTI_KEY_DIFFERENT_ENTITY
    assert conflict.article_ids == (1, 2), "全部候选都要留在证据里（升序）"
    assert (conflict.source_id, conflict.external_id, conflict.url, conflict.title) == (
        "s1",
        "guid-A",
        "https://e.com/b",
        "A",
    )
    assert conflict.observed_at == STAMP
    assert snapshot(repo) == before


def test_conflict_is_readable_from_the_run_row_afterwards(repo: Repository) -> None:
    """冲突落进 `crawl_runs.failure_categories`：事后仍可查（不只存在于内存计数里）。"""
    repo.ingest_source("run-1", "s1", [cand(external_id="guid-A", title="A", summary="a")])
    seed_run(repo, "run-2")
    repo.ingest_source("run-2", "s1", [cand(url="https://e.com/b", title="B", summary="b")])
    seed_run(repo, "run-3")
    repo.ingest_source(
        "run-3", "s1", [cand(external_id="guid-A", url="https://e.com/b", title="A")]
    )
    # 同一轮里再来一次：计数累加，而不是覆盖
    repo.ingest_source(
        "run-3", "s1", [cand(external_id="guid-A", url="https://e.com/b", title="A")]
    )

    assert failure_categories(repo, "run-3") == {"identity_conflict_multi_key_different_entity": 2}
    assert "identity_conflict" not in json.dumps(failure_categories(repo, "run-1"))


# ───────────────────────── 整轮：报告里能看到、轮次不被打断 ─────────────────────────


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
        raw_store=RawObjectStore(tmp_path / "raw"),
    )


def test_run_report_shows_the_conflict_count_and_the_run_completes(tmp_path: Path) -> None:
    """整轮证据：冲突计数进运行报告与 `crawl_runs`，两个信源都照常完成。"""
    with AcqServer() as server:
        runner = build_runner(tmp_path, server, ["/ok.xml", "/atom.xml"])
        repo = runner.repository
        repo.sync_sources(runner.registry.all())
        seed_run(repo, "seed-run")
        # 预置历史：GUID `guid-1` 属 A（无 URL），`/one` 属 B —— 下一次抓取必然冲突
        repo.ingest_source(
            "seed-run", "src-0", [cand(source_id="src-0", external_id="guid-1", title="A")]
        )
        repo.ingest_source(
            "seed-run", "src-0", [cand(source_id="src-0", url=server.url("/one"), title="B")]
        )
        before_articles = count(repo, "articles")
        result = asyncio.run(runner.run())
        run_row = repo.get_run(result.report.run_id)

    assert result.report.successful_sources == 2
    assert result.report.failed_sources == 0
    assert result.ingest.identity_conflicts == {
        IdentityConflictKind.MULTI_KEY_DIFFERENT_ENTITY.value: 1
    }
    assert result.ingest.new_articles == 2  # /ok.xml 的 guid-2/two + /atom.xml 的 atom-1
    assert count(repo, "articles") == before_articles + 2
    assert result.report.failure_categories == {"identity_conflict_multi_key_different_entity": 1}
    assert run_row is not None
    assert json.loads(str(run_row["failure_categories"])) == {
        "identity_conflict_multi_key_different_entity": 1
    }
    assert url_owner(repo, server.url("/one")) == 2
