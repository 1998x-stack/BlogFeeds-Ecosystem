"""legacy Markdown 导入（P2-B Task 6）：真实资产 + 合成边界。

测试分两半，理由不同：

* **真实 ``legacy/`` 树**（受 ``tests/test_legacy_assets.py`` 守卫、已提交、稳定）：断言**实测**
  的文件数/条目数/去重数/导入数与"第二次运行 0 新增"。这些数字是对外证据
  （``docs/evidence/P2/migration-report.md``），换掉任何一条都必须显式改这里；
* **``tmp_path`` 合成树**：覆盖真实资产里没有的形状——无身份条目、未注册来源（pending）、
  无法解析的文件/条目。真树里那 1 条无身份条目（``rss-only-post-1``）也被单独锁定。

三条不可退让的规则各有专门用例：快照日期**不**写 ``published_at``、``combined_raw`` 的副本只计数
不插入、``legacy/`` 跑完必须字节不变（用 ``legacy_manifest`` 的 sha256 清单核对）。
"""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path
from typing import Dict, Iterator, List, Mapping, Sequence

import pytest

from blogfeeds.application.legacy_import import (
    LEGACY_EXTRACTION_METHOD,
    SKIPPED_MISSING_SOURCE,
    SKIPPED_UNPARSABLE,
    LegacyImportReport,
    import_legacy,
)
from blogfeeds.domain.identity import SKIPPED_NO_IDENTITY
from blogfeeds.domain.sources import DEFAULT_CONFIG_RELPATH, FeedSource, SourceRegistry
from blogfeeds.storage.database import Database
from blogfeeds.storage.repository import Repository
from conftest import run_cli

REPO_ROOT = Path(__file__).resolve().parents[1]
LEGACY_DIR = REPO_ROOT / "legacy"

# ``scripts/`` 不是包：按文件名直接导入迁移脚本，复用它的 sha256 清单（与 test_legacy_assets 同法）
sys.path.insert(0, str(REPO_ROOT / "scripts"))

from migrate_legacy_assets import legacy_manifest  # noqa: E402

#: 真实资产的实测条数（2026-12-14，HEAD=512 tests green 时观察所得）
EXPECTED_FILES = 22  # 21 份 summary + 1 份 combined_raw
EXPECTED_RECORDS = 416  # 208 条 summary + 208 条 combined（同源逐字拼接）
EXPECTED_ACCEPTED = 207  # 208 条 summary 里 1 条是 RSS-only 占位（无身份）
EXPECTED_DEDUPLICATED = 208  # combined 的每一条都与同日 summary 重复
EXPECTED_SKIPPED = 1  # bernsteinbear 的 `rss-only-post-1`
EXPECTED_PENDING: List[str] = []  # 21 个来源目录都在注册表里
SNAPSHOT_DATE = "2026-06-19"

#: ``legacy/index.json`` 里 ``total_entries_on_date`` 的实测值：只用于**核对**，绝不用于建文章
INDEX_ENTRIES_ON_DATE = 208


# ───────────────────────── 装置 ─────────────────────────


def make_repo(path: Path, sources: Sequence[FeedSource] = ()) -> Repository:
    """建一个已迁移的库；``sources`` 入库即"注册表快照"。"""
    db = Database(path)
    db.migrate()
    repository = Repository(db)
    if sources:
        repository.sync_sources(sources)
    return repository


def real_sources() -> List[FeedSource]:
    """仓库注册表（``config/sources.yaml``）里的全部信源。"""
    return list(SourceRegistry.load(REPO_ROOT / DEFAULT_CONFIG_RELPATH).all())


def scalar(repo: Repository, sql: str, params: Sequence[object] = ()) -> int:
    """读一个整数标量（测试里出现次数很多，单独收一处）。"""
    return int(repo.db.conn.execute(sql, tuple(params)).fetchone()[0])


def count_articles(repo: Repository) -> int:
    return scalar(repo, "SELECT COUNT(*) FROM articles")


def count_versions(repo: Repository) -> int:
    return scalar(repo, "SELECT COUNT(*) FROM article_versions")


def write_tree(root: Path, files: Mapping[str, str]) -> Path:
    """按 ``相对路径 -> 文本`` 铺一棵合成树。"""
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return root


def alpha_summary(date: str = "2026-06-18") -> str:
    return (
        "# Alpha.Example Daily Summary - %s\n\n"
        "- [Alpha One](https://alpha.example/one)\n"
        "- [Alpha Two](https://alpha.example/two)\n"
        "- [RSS only](rss-only-post-1)\n" % date
    )


def synthetic_tree(root: Path) -> Path:
    """合成树：1 个已注册信源 + 1 个未注册信源 + combined 副本 + 1 个无法解码的文件。"""
    write_tree(
        root,
        {
            "sources/alpha.example/Daily/summary_2026-06-18.md": alpha_summary(),
            "sources/ghost.example/Daily/summary_2026-06-18.md": (
                "# Ghost.Example Daily Summary - 2026-06-18\n\n"
                "- [Ghost One](https://ghost.example/one)\n"
            ),
            "sources/broken.example/Daily/summary_2026-06-18.md": (
                "# Broken.Example Daily Summary - 2026-06-18\n\n"
                "- [unclosed link](https://broken.example/x\n"
            ),
            "combined_raw_2026-06-18.md": (
                "# Combined Raw Feed Summary - 2026-06-18\n\n"
                "*Aggregated from 1 source feeds on 2026-06-18*\n\n"
                "---\n\n" + alpha_summary() + "\n---\n\n"
            ),
        },
    )
    # 非 UTF-8：读得出字节但没有内容可消费（parse_errors 只计文件，不伪造条目）
    (root / "sources" / "bytes.example" / "Daily").mkdir(parents=True)
    (root / "sources" / "bytes.example" / "Daily" / "summary_2026-06-18.md").write_bytes(
        b"\xff\xfe# not utf-8\n"
    )
    return root


def fixture_source(source_id: str) -> FeedSource:
    return FeedSource(
        source_id=source_id,
        name=source_id,
        feed_url="https://%s/feed" % source_id,
        website_url="https://%s" % source_id,
        folder=source_id,
    )


@pytest.fixture()
def repo(tmp_path: Path) -> Iterator[Repository]:
    """空库 + 真实仓库注册表（真实资产测试用）。"""
    repository = make_repo(tmp_path / "real.sqlite", real_sources())
    try:
        yield repository
    finally:
        repository.db.close()


@pytest.fixture()
def synthetic_repo(tmp_path: Path) -> Iterator[Repository]:
    """合成树：只注册 alpha.example（ghost / broken / bytes 都不在注册表里）。"""
    repository = make_repo(tmp_path / "synthetic.sqlite", [fixture_source("alpha.example")])
    try:
        yield repository
    finally:
        repository.db.close()


# ───────────────────────── 真实资产：计数 ─────────────────────────


def test_real_tree_first_run_imports_observed_counts(repo: Repository) -> None:
    """首次导入：实测文件数、条目数、去重数与导入数（证据文件引用同一组数字）。"""
    report = import_legacy(LEGACY_DIR, repo, dry_run=False)
    assert report.files_discovered == EXPECTED_FILES
    assert report.files_parsed == EXPECTED_FILES
    assert report.records_discovered == EXPECTED_RECORDS
    assert report.records_accepted == EXPECTED_ACCEPTED
    assert report.records_imported == EXPECTED_ACCEPTED
    assert report.versions_inserted == EXPECTED_ACCEPTED
    assert report.records_deduplicated == EXPECTED_DEDUPLICATED
    assert report.records_skipped == EXPECTED_SKIPPED
    assert report.skipped_by_reason == {SKIPPED_NO_IDENTITY: EXPECTED_SKIPPED}
    assert report.identity_conflicts == 0
    assert report.parse_errors == 0
    assert report.pending_sources == EXPECTED_PENDING
    # 报告自洽：发现 = 接受 + 去重 + 跳过
    assert (
        report.records_discovered
        == report.records_accepted + report.records_deduplicated + report.records_skipped
    )
    assert count_articles(repo) == EXPECTED_ACCEPTED
    assert count_versions(repo) == EXPECTED_ACCEPTED
    # index.json 的 total_entries_on_date（208）只用于核对：导入数**不**等于它
    assert report.records_imported == EXPECTED_ACCEPTED
    assert report.records_imported != INDEX_ENTRIES_ON_DATE


def test_real_tree_dry_run_writes_nothing_and_matches_real_run(repo: Repository) -> None:
    """dry-run 不写库，但报告与真跑逐字段一致（同一套代码，跑在影子库上）。"""
    before = (
        count_articles(repo),
        count_versions(repo),
        scalar(repo, "SELECT COUNT(*) FROM article_observations"),
        scalar(repo, "SELECT COUNT(*) FROM legacy_import_records"),
        scalar(repo, "SELECT COUNT(*) FROM crawl_runs"),
    )
    dry = import_legacy(LEGACY_DIR, repo, dry_run=True)
    after = (
        count_articles(repo),
        count_versions(repo),
        scalar(repo, "SELECT COUNT(*) FROM article_observations"),
        scalar(repo, "SELECT COUNT(*) FROM legacy_import_records"),
        scalar(repo, "SELECT COUNT(*) FROM crawl_runs"),
    )
    assert after == before, "dry-run 改动了真库"
    assert dry.dry_run is True
    assert dry.records_imported == EXPECTED_ACCEPTED

    real = import_legacy(LEGACY_DIR, repo, dry_run=False)
    assert real.dry_run is False
    assert real.run_id != dry.run_id
    for field in (
        "files_discovered",
        "files_parsed",
        "records_discovered",
        "records_accepted",
        "records_imported",
        "versions_inserted",
        "records_deduplicated",
        "records_skipped",
        "identity_conflicts",
        "missing_timestamps",
        "parse_errors",
        "skipped_by_reason",
        "pending_sources",
    ):
        assert getattr(real, field) == getattr(dry, field), field


def test_real_tree_second_run_is_noop(repo: Repository) -> None:
    """幂等：第二次运行新增 0 篇文章、0 个版本，只多一份账本。"""
    first = import_legacy(LEGACY_DIR, repo, dry_run=False)
    articles, versions = count_articles(repo), count_versions(repo)
    records = scalar(repo, "SELECT COUNT(*) FROM legacy_import_records")
    second = import_legacy(LEGACY_DIR, repo, dry_run=False)
    assert first.records_imported == EXPECTED_ACCEPTED
    assert second.records_imported == 0
    assert second.versions_inserted == 0
    assert count_articles(repo) == articles
    assert count_versions(repo) == versions
    # 每个 run 各有独立 run_id，账本按 run 追加（历史不被覆盖）
    assert second.run_id != first.run_id
    assert scalar(repo, "SELECT COUNT(*) FROM legacy_import_records") == records * 2
    assert scalar(repo, "SELECT COUNT(DISTINCT run_id) FROM legacy_import_records") == 2
    # 每一次观察都记在独立 run 上（article_observations 的唯一键是 article+run）
    assert scalar(repo, "SELECT COUNT(*) FROM article_observations") == EXPECTED_ACCEPTED * 2


def test_no_published_at_is_ever_fabricated(repo: Repository) -> None:
    """快照日期只进观察记录，绝不是发布时间。"""
    report = import_legacy(LEGACY_DIR, repo, dry_run=False)
    assert scalar(repo, "SELECT COUNT(*) FROM article_versions WHERE published_at IS NOT NULL") == 0
    assert scalar(repo, "SELECT COUNT(*) FROM articles WHERE first_published_at IS NOT NULL") == 0
    observed = scalar(repo, "SELECT COUNT(DISTINCT observed_at) FROM article_observations")
    assert observed == 1
    assert (
        scalar(
            repo,
            "SELECT COUNT(*) FROM article_observations WHERE observed_at = ?",
            ("%sT00:00:00.000000Z" % SNAPSHOT_DATE,),
        )
        == EXPECTED_ACCEPTED
    )
    assert report.missing_timestamps == report.records_accepted


def test_imported_versions_are_legacy_markdown_l1_and_still_pending_extraction(
    repo: Repository,
) -> None:
    """来源标记/等级/提取状态：legacy_markdown + L1_FEED_SUMMARY + 仍待提取。"""
    import_legacy(LEGACY_DIR, repo, dry_run=False)
    assert (
        scalar(
            repo,
            "SELECT COUNT(*) FROM article_versions WHERE extraction_method = ?",
            (LEGACY_EXTRACTION_METHOD,),
        )
        == EXPECTED_ACCEPTED
    )
    assert (
        scalar(
            repo, "SELECT COUNT(*) FROM article_versions WHERE content_quality = 'L1_FEED_SUMMARY'"
        )
        == EXPECTED_ACCEPTED
    )
    # 仍待提取：历史 Markdown 只有标题，正文获取是 extract --pending 的活
    assert (
        scalar(
            repo, "SELECT COUNT(*) FROM article_versions WHERE extraction_status = 'not_attempted'"
        )
        == EXPECTED_ACCEPTED
    )


def test_combined_duplicates_are_counted_not_inserted(repo: Repository) -> None:
    """``combined_raw`` 的 208 条全部与同日 summary 重复：计数，不插入。"""
    report = import_legacy(LEGACY_DIR, repo, dry_run=False)
    assert report.records_deduplicated == EXPECTED_DEDUPLICATED
    # 去重后的文章数 = summary 条目数 - 无身份条目
    assert count_articles(repo) == EXPECTED_ACCEPTED
    # 账本里只有一份 combined（路径相对 legacy/，所以没有目录前缀）
    rows = [
        tuple(row)
        for row in repo.db.conn.execute(
            "SELECT inserted_articles, deduplicated FROM legacy_import_records"
            " WHERE path LIKE 'combined%'"
        ).fetchall()
    ]
    assert rows == [(0, EXPECTED_DEDUPLICATED)]


def test_ledger_records_every_consumed_file_with_its_sha256(repo: Repository) -> None:
    """账本逐文件：路径相对 ``legacy/``，sha256 与文件字节一致。"""
    import_legacy(LEGACY_DIR, repo, dry_run=False)
    rows = [
        tuple(row)
        for row in repo.db.conn.execute(
            "SELECT path, sha256, parsed_entries, inserted_articles FROM legacy_import_records"
            " ORDER BY path"
        ).fetchall()
    ]
    assert len(rows) == EXPECTED_FILES
    for rel, digest, parsed_entries, inserted in rows:
        assert hashlib.sha256((LEGACY_DIR / str(rel)).read_bytes()).hexdigest() == digest
        assert int(parsed_entries) >= int(inserted)
    assert sum(int(row[3]) for row in rows) == EXPECTED_ACCEPTED
    assert sum(int(row[2]) for row in rows) == EXPECTED_RECORDS


def test_legacy_tree_is_byte_identical_after_import(repo: Repository) -> None:
    """``legacy/`` 只读：导入前后 sha256 清单完全一致（``MANIFEST.json`` 仍然有效）。"""
    before = legacy_manifest(LEGACY_DIR)
    assert before, "sha256 清单为空说明 git 辅助函数没跑起来"
    import_legacy(LEGACY_DIR, repo, dry_run=True)
    import_legacy(LEGACY_DIR, repo, dry_run=False)
    import_legacy(LEGACY_DIR, repo, dry_run=False)
    assert legacy_manifest(LEGACY_DIR) == before


def test_report_json_is_parseable_and_stable(repo: Repository) -> None:
    """``as_dict()`` 输出可 JSON 序列化、键序固定、两次运行同形。"""
    first = import_legacy(LEGACY_DIR, repo, dry_run=False)
    second = import_legacy(LEGACY_DIR, repo, dry_run=True)
    payload = first.as_dict()
    text = json.dumps(payload, ensure_ascii=False, indent=2)
    assert json.loads(text) == payload
    assert json.dumps(payload, ensure_ascii=False, indent=2) == text
    assert list(payload) == [
        "run_id",
        "dry_run",
        "files_discovered",
        "files_parsed",
        "records_discovered",
        "records_accepted",
        "records_imported",
        "versions_inserted",
        "records_deduplicated",
        "records_skipped",
        "identity_conflicts",
        "missing_timestamps",
        "parse_errors",
        "skipped_by_reason",
        "pending_sources",
    ]
    assert list(second.as_dict()) == list(payload)
    assert payload["pending_sources"] == EXPECTED_PENDING
    assert payload["skipped_by_reason"] == {SKIPPED_NO_IDENTITY: 1}


# ───────────────────────── 合成树：边界 ─────────────────────────


def test_entry_without_identity_is_skipped_and_counted(
    synthetic_repo: Repository, tmp_path: Path
) -> None:
    """无身份条目（RSS-only 占位不是 URL）跳过并计数，同源的其余条目照常入库。"""
    root = synthetic_tree(tmp_path / "legacy")
    report = import_legacy(root, synthetic_repo, dry_run=False)
    assert report.skipped_by_reason[SKIPPED_NO_IDENTITY] == 1
    titles = {
        str(row[0])
        for row in synthetic_repo.db.conn.execute(
            "SELECT title FROM articles WHERE source_id = 'alpha.example'"
        ).fetchall()
    }
    assert titles == {"Alpha One", "Alpha Two"}
    assert count_articles(synthetic_repo) == 2
    # combined 里的同一条（标题+链接相同）已计入去重，不再单独算"无身份"
    assert report.records_deduplicated == 3


def test_missing_source_folder_is_reported_as_pending_and_imports_after_registration(
    synthetic_repo: Repository, tmp_path: Path
) -> None:
    """未注册来源：不建文章、不静默丢弃；注册后重跑即可导入（pending 的含义）。"""
    root = synthetic_tree(tmp_path / "legacy")
    report = import_legacy(root, synthetic_repo, dry_run=False)
    assert SKIPPED_MISSING_SOURCE in report.skipped_by_reason
    assert "ghost.example" in report.pending_sources
    assert (
        scalar(synthetic_repo, "SELECT COUNT(*) FROM articles WHERE source_id = 'ghost.example'")
        == 0
    )
    assert count_articles(synthetic_repo) == 2  # 只有 alpha.example 的两篇
    # 被 pending 的文件仍然留下账本行（sha256 + skipped），读者能看到它被消费过
    assert (
        scalar(
            synthetic_repo,
            "SELECT skipped FROM legacy_import_records WHERE path = ?",
            ("sources/ghost.example/Daily/summary_2026-06-18.md",),
        )
        == 1
    )

    synthetic_repo.sync_sources([fixture_source("alpha.example"), fixture_source("ghost.example")])
    second = import_legacy(root, synthetic_repo, dry_run=False)
    assert "ghost.example" not in second.pending_sources
    assert second.records_imported == 1
    assert (
        scalar(synthetic_repo, "SELECT COUNT(*) FROM articles WHERE source_id = 'ghost.example'")
        == 1
    )


def test_unparsable_file_and_entry_are_counted_not_guessed(
    synthetic_repo: Repository, tmp_path: Path
) -> None:
    """无法解码的文件与括号不配对的条目：计入 unparsable，不猜标题或链接。"""
    root = synthetic_tree(tmp_path / "legacy")
    report = import_legacy(root, synthetic_repo, dry_run=False)
    assert report.parse_errors == 2  # bytes.example（解码失败）+ broken.example（条目结构坏）
    assert report.skipped_by_reason[SKIPPED_UNPARSABLE] == 2
    assert report.files_discovered == 5
    assert report.files_parsed == 4  # 解码失败的那份没有解析成功
    assert (
        scalar(synthetic_repo, "SELECT COUNT(*) FROM articles WHERE source_id = 'broken.example'")
        == 0
    )


def test_synthetic_snapshot_date_is_observation_not_publication(
    synthetic_repo: Repository, tmp_path: Path
) -> None:
    """合成树同样不伪造时间：``published_at`` 全空，日期落在观察记录上。"""
    root = synthetic_tree(tmp_path / "legacy")
    import_legacy(root, synthetic_repo, dry_run=False)
    assert (
        scalar(
            synthetic_repo, "SELECT COUNT(*) FROM article_versions WHERE published_at IS NOT NULL"
        )
        == 0
    )
    assert (
        scalar(
            synthetic_repo,
            "SELECT COUNT(*) FROM article_observations WHERE observed_at = ?",
            ("2026-06-18T00:00:00.000000Z",),
        )
        == 2
    )


def test_empty_legacy_root_imports_nothing(tmp_path: Path) -> None:
    """空目录：报告全 0，不建 run 记录以外的任何东西（不崩、不猜）。"""
    repository = make_repo(tmp_path / "empty.sqlite", real_sources())
    try:
        root = tmp_path / "legacy"
        (root / "sources").mkdir(parents=True)
        report = import_legacy(root, repository, dry_run=False)
        assert report.files_discovered == 0
        assert report.records_imported == 0
        assert count_articles(repository) == 0
    finally:
        repository.db.close()


# ───────────────────────── CLI 端到端 ─────────────────────────


def _cli_tree(tmp_path: Path) -> Path:
    """最小可用仓库：``config/sources.yaml``（项目根哨兵）+ ``legacy/`` 合成树。"""
    base = tmp_path / "base"
    write_tree(
        base,
        {
            "config/sources.yaml": (
                "version: 1\nsources:\n"
                "- id: alpha.example\n  name: alpha.example\n"
                "  feed_url: https://alpha.example/feed\n"
                "  website_url: https://alpha.example\n"
                "  enabled: true\n  folder: alpha.example\n"
            ),
            "legacy/sources/alpha.example/Daily/summary_2026-06-18.md": alpha_summary(),
        },
    )
    return base


def test_cli_dry_run_then_real_run_then_noop(tmp_path: Path) -> None:
    """``feed.py migrate legacy``：dry-run 只报告，真跑导入，再跑 0 新增。"""
    base = _cli_tree(tmp_path)
    dry = run_cli(["migrate", "legacy", "--dry-run", "--json"], base)
    assert dry.returncode == 0, dry.stderr
    payload = json.loads(dry.stdout)
    assert payload["dry_run"] is True
    assert payload["records_imported"] == 2

    real = run_cli(["migrate", "legacy", "--json"], base)
    assert real.returncode == 0, real.stderr
    payload = json.loads(real.stdout)
    assert payload["dry_run"] is False
    # 真跑还是 2：证明 dry-run 没有把这两篇提前塞进库
    assert payload["records_imported"] == 2

    again = run_cli(["migrate", "legacy", "--json"], base)
    assert again.returncode == 0, again.stderr
    payload = json.loads(again.stdout)
    assert payload["records_imported"] == 0
    assert payload["versions_inserted"] == 0


def test_cli_human_output_lists_counts(tmp_path: Path) -> None:
    """非 ``--json`` 输出人可读计数（stderr 留给日志）。"""
    base = _cli_tree(tmp_path)
    result = run_cli(["migrate", "legacy", "--dry-run"], base)
    assert result.returncode == 0, result.stderr
    assert "files=1 parsed=1" in result.stdout
    assert "missing_timestamps=2/2" in result.stdout
    assert "(dry-run)" in result.stdout


def test_cli_migrate_legacy_requires_known_action(tmp_path: Path) -> None:
    """``migrate`` 必须有子动作；未知动作是用法错误（退出码 2）。"""
    base = _cli_tree(tmp_path)
    assert run_cli(["migrate"], base).returncode == 2
    assert run_cli(["migrate", "bogus"], base).returncode == 2


def test_report_dataclass_defaults_are_zeroed() -> None:
    """报告初始值全 0（空数据库/空目录时不会残留上一轮计数）。"""
    report = LegacyImportReport(run_id="legacy-x", dry_run=True)
    payload: Dict[str, object] = report.as_dict()
    assert payload["records_skipped"] == 0
    assert payload["skipped_by_reason"] == {}
    assert payload["pending_sources"] == []
