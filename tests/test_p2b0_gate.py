"""Gate G2-B0 的机器可检查断言（P2-B.0 Task 5）。

本文件是 ``scripts/verify_p2b0.sh`` 的 **CI 等价物**：脚本证明"门在整棵工作树上跑绿了"
（含全量测试、静态检查、P0 探针、变异验证、gitleaks），这些用例把同一批**结构性结论**
钉进 pytest，让 CI 的 ``pytest -q`` 也守住它们——脚本可以被人忘掉，测试不会。

三类断言
--------
1. **迁移编号 = 0001 + 0002 + 0003 + 0004**（计划的"为什么不新增迁移编号"只对 P2-B.0 成立）：P2-B.0
   阶段目录里只有 ``0001_initial.sql``；P2-B Task 3 合法拥有 ``0002_article_content.sql``。
   P2-C Task1/11 新增 0003/0004；当前目录精确断言四份文件，继续锁住 0001 字节。全新库
   ``applied_versions() == [1, 2, 3, 4]`` 且每行 ``schema_migrations`` 都有非空 ``checksum``。
2. **v1 -> v2 的 schema 差异只有 checksum 与 0002 新增的列/表**：比较"本阶段之前的库"
   （P1-C 当年那份两列 marker 表 + 0001 schema）与"全新库"的全部表结构；0001 建的表除
   ``articles`` / ``article_versions`` 追加列外逐列相同。
3. **四个加固缺陷各有一条冒烟断言**，且都从**公开入口**进入
   （``Database.migrate`` / ``PinnedResolver`` / ``AsyncHttpClient`` / ``Repository`` /
   ``Repository.recover_stale_runs``）——不是把这些模块再测一遍，而是证明
   "门检查的行为在公开路径上真的可达"。

刻意不写的东西：不复制四个回归模块的用例（那是 ``test_migration_atomicity`` /
``test_dns_binding`` / ``test_identity_conflict`` / ``test_run_recovery`` 的职责），
也不断言实现细节（内部函数名、日志文本）。
"""

from __future__ import annotations

import asyncio
import hashlib
import shutil
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Dict, List

import pytest

from blogfeeds.acquisition.async_http import AsyncHttpClient
from blogfeeds.acquisition.normalize import ArticleCandidate
from blogfeeds.acquisition.pinned_resolver import PinnedResolver
from blogfeeds.domain.config import Settings
from blogfeeds.domain.errors import EXIT_CONFIG, ProxyNotSupportedError, StorageError
from blogfeeds.domain.sources import FeedSource
from blogfeeds.domain.url_policy import UrlPolicy
from blogfeeds.storage import Database, Repository
from blogfeeds.storage.database import format_ts
from blogfeeds.storage.repository import IdentityConflictKind

MIGRATIONS_DIR = (
    Path(__file__).resolve().parents[1] / "src" / "blogfeeds" / "storage" / "migrations"
)
BASELINE = MIGRATIONS_DIR / "0001_initial.sql"

#: 计划 Global Constraints 钉住的基线字节（改动它 = 伪造历史）
BASELINE_SHA256 = "c4665dbffc29889eea604accb7ecb41e3cc35a7757d32e099d27f245cb22d7a5"

#: P1-C 交付的 10 张表（v1 老库）；0002 之后另有 :data:`NEW_TABLES`
PRE_PHASE_TABLES = frozenset(
    {
        "schema_migrations",
        "sources",
        "source_state",
        "crawl_runs",
        "fetch_attempts",
        "raw_objects",
        "articles",
        "article_identities",
        "article_versions",
        "article_observations",
    }
)

#: 0002 新增的表
NEW_TABLES = frozenset(
    {"extraction_attempts", "article_identity_conflicts", "legacy_import_records"}
)

EXPECTED_TABLES = PRE_PHASE_TABLES | NEW_TABLES

CLOCK = datetime(2026, 12, 11, 9, 0, tzinfo=timezone.utc)


# ───────────────────────── 装置 ─────────────────────────


def sha256_file(path: Path) -> str:
    """按**字节**算 sha256（解码后重编码会改变换行符/BOM）。"""
    return hashlib.sha256(path.read_bytes()).hexdigest()


def table_shape(db_path: Path) -> Dict[str, List[str]]:
    """``{表名: [列名, …]}``——只看 ``sqlite_master`` 里的表与 ``PRAGMA table_info`` 的列序。

    不比较 ``sqlite_%`` 内部表（它们由 SQLite 自己维护，不属于本仓 schema）。
    """
    conn = sqlite3.connect(str(db_path))
    try:
        tables = [
            str(row[0])
            for row in conn.execute(
                "SELECT name FROM sqlite_master"
                " WHERE type = 'table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
            )
        ]
        return {
            table: [str(row[1]) for row in conn.execute("PRAGMA table_info(%s)" % table)]
            for table in tables
        }
    finally:
        conn.close()


def make_pre_phase_database(path: Path) -> None:
    """按 P1-C 当年的写法造一个"本阶段之前"的库（只用于装置，不用于生产路径）。

    那时的 ``schema_migrations`` 只有 ``(version, applied_at)`` 两列，``0001`` 的 schema 由
    ``executescript`` 一次性建出，marker 行随后插入。**不**用修复后的 ``migrate()``——那会用
    今天的实现伪造"历史"。
    """
    conn = sqlite3.connect(str(path))
    try:
        conn.executescript(BASELINE.read_text(encoding="utf-8"))
        conn.execute(
            "INSERT INTO schema_migrations(version, applied_at)"
            " VALUES (1, '2025-12-01T00:00:00.000000Z')"
        )
        conn.commit()
    finally:
        conn.close()


def migrated_copy(tmp_path: Path, name: str) -> Database:
    db = Database(tmp_path / name)
    db.migrate()
    return db


def candidate(source_id: str = "s1", **overrides: object) -> ArticleCandidate:
    fields: Dict[str, object] = {
        "source_id": source_id,
        "title": "Title",
        "discovered_at": CLOCK,
        "summary": "body",
    }
    fields.update(overrides)
    return ArticleCandidate(**fields)  # type: ignore[arg-type]


# ───────────── 1. 迁移编号 = 0001 + 0002 ─────────────


def test_migration_directory_holds_the_baseline_and_the_p2b_migration() -> None:
    """P2-B.0 不新增迁移；P2-B Task 3 合法拥有 ``0002``。

    绊线：再有人新增迁移时必须同步改这里的期望集合，拦住"悄悄多了一个迁移"。
    """
    names = sorted(p.name for p in MIGRATIONS_DIR.glob("[0-9][0-9][0-9][0-9]_*.sql"))
    assert names == [
        "0001_initial.sql",
        "0002_article_content.sql",
        "0003_jobs_and_fts.sql",
        "0004_content_snapshots.sql",
    ]


def test_baseline_migration_bytes_are_unchanged() -> None:
    """checksum 语义成立的前提：0001 的字节一个都没动。"""
    assert sha256_file(BASELINE) == BASELINE_SHA256


def test_fresh_database_migrates_to_version_4_with_non_null_checksums(tmp_path: Path) -> None:
    db = migrated_copy(tmp_path, "fresh.db")
    try:
        assert db.applied_versions() == [1, 2, 3, 4]
        rows = db.conn.execute(
            "SELECT version, applied_at, checksum FROM schema_migrations ORDER BY version"
        ).fetchall()
        assert [row["version"] for row in rows] == [1, 2, 3, 4]
        assert all(row["applied_at"] for row in rows)
        assert rows[0]["checksum"] == BASELINE_SHA256
        assert rows[1]["checksum"] == sha256_file(MIGRATIONS_DIR / "0002_article_content.sql")
        assert rows[2]["checksum"] == sha256_file(MIGRATIONS_DIR / "0003_jobs_and_fts.sql")
        assert rows[3]["checksum"] == sha256_file(MIGRATIONS_DIR / "0004_content_snapshots.sql")
        # 只校验不应用：已应用文件与记录必须一致
        assert db.verify_applied_migrations() == [1, 2, 3, 4]
    finally:
        db.close()


# ───────────── 2. v1 -> v2 的 schema 差异 = checksum + 0002 ─────────────


def test_schema_difference_from_a_pre_phase_database_is_checksum_plus_0002(
    tmp_path: Path,
) -> None:
    """逐表比较 ``PRAGMA table_info``：0001 的表只追加列，另有三张新表。

    ``schema_migrations`` 由 ``[version, applied_at]`` 变成
    ``[version, applied_at, checksum]``；``articles`` 追加 ``language``；
    ``article_versions`` 追加 0002 的七个正文/提取列。其余 0001 表逐列相同。
    """
    pre_phase_path = tmp_path / "pre_phase.db"
    make_pre_phase_database(pre_phase_path)

    post_phase_path = tmp_path / "post_phase.db"
    # 历史阶段的精确结构断言只应用该阶段的真实迁移字节。
    v2_migrations = tmp_path / "v2_migrations"
    v2_migrations.mkdir()
    for name in ("0001_initial.sql", "0002_article_content.sql"):
        shutil.copy2(MIGRATIONS_DIR / name, v2_migrations / name)
    db = Database(post_phase_path)
    try:
        assert db.migrate(v2_migrations) == [1, 2]
        assert db.migrate(v2_migrations) == []
        assert db.applied_versions() == [1, 2]
    finally:
        db.close()

    before = table_shape(pre_phase_path)
    after = table_shape(post_phase_path)
    assert set(before) == set(PRE_PHASE_TABLES)
    assert set(after) == set(EXPECTED_TABLES)

    for table in sorted(PRE_PHASE_TABLES):
        if table == "schema_migrations":
            assert before[table] == ["version", "applied_at"]
            assert after[table] == ["version", "applied_at", "checksum"]
            continue
        if table == "articles":
            assert after[table] == before[table] + ["language"]
            continue
        if table == "article_versions":
            assert after[table] == before[table] + [
                "content_text",
                "content_quality",
                "extraction_method",
                "extractor_version",
                "extraction_status",
                "error_reason",
                "content_length",
            ]
            continue
        assert after[table] == before[table], "表 %s 的列在本阶段发生了变化" % table


def test_fresh_database_passes_integrity_and_foreign_key_checks(tmp_path: Path) -> None:
    db = migrated_copy(tmp_path, "integrity.db")
    try:
        assert db.integrity_check() == "ok"
        assert db.foreign_key_check() == []
    finally:
        db.close()


# ───────────── 3. 四个缺陷各一条公开入口冒烟 ─────────────


def test_bf_db_001_a_half_broken_migration_leaves_the_database_untouched(tmp_path: Path) -> None:
    """BF-DB-001：``Database.migrate`` 失败后 schema / 版本号都不许变（一个事务）。"""
    migrations = tmp_path / "migrations"
    shutil.copytree(MIGRATIONS_DIR, migrations)
    (migrations / "0005_half_bad.sql").write_text(
        "CREATE TABLE half_done(x INTEGER);\nINSERT INTO no_such_table VALUES (1);",
        encoding="utf-8",
    )
    db = Database(tmp_path / "atomic.db")
    try:
        db.migrate()
        with pytest.raises(StorageError):
            db.migrate(migrations)
        assert db.applied_versions() == [1, 2, 3, 4]
        assert "half_done" not in table_shape(tmp_path / "atomic.db")
        assert db.integrity_check() == "ok"
    finally:
        db.close()


def test_g36_the_pinned_resolver_never_falls_back_to_system_resolution() -> None:
    """G36：连接层只认**已校验**地址；未登记的 host 一律失败，绝不自行解析。"""
    resolver = PinnedResolver({"validated.test": ("127.0.0.1",)})

    async def resolve(host: str) -> List[str]:
        # ``host`` 是真正要拨号的地址；``hostname`` 仍是原始主机名（TLS/SNI 用它）
        answers = await resolver.resolve(host, 443)
        return sorted(str(answer["host"]) for answer in answers)

    assert asyncio.run(resolve("validated.test")) == ["127.0.0.1"]
    with pytest.raises(OSError):
        asyncio.run(resolve("unvalidated.test"))


def test_g38_http_proxy_on_the_ingest_path_is_a_config_error(tmp_path: Path) -> None:
    """G38：入库路径 DIRECT only——配了代理就在任何连接之前以退出码 3 失败。"""
    settings = Settings.from_env(
        environ={
            "BLOG_FEEDS_BASE_DIR": str(tmp_path),
            "BLOG_FEEDS_HTTP_PROXY": "http://127.0.0.1:7890",
        }
    )

    async def fetch() -> None:
        async with AsyncHttpClient(settings, UrlPolicy()):
            pytest.fail("进入上下文就应当报错，不该建立 session")

    with pytest.raises(ProxyNotSupportedError) as exc:
        asyncio.run(fetch())
    assert exc.value.exit_code == EXIT_CONFIG


def test_bf_id_001_conflicting_identity_keys_are_recorded_instead_of_merged(
    tmp_path: Path,
) -> None:
    """BF-ID-001：``external_id`` 指 A、``url`` 指 B —— 不覆盖、不合并，只留可查的 kind。"""
    db = migrated_copy(tmp_path, "identity.db")
    try:
        repository = Repository(db)
        repository.sync_sources(
            [FeedSource(source_id="s1", name="s1", feed_url="https://s1.invalid/feed")]
        )
        repository.start_run("run-1", CLOCK, configured_sources=1, enabled_sources=1)
        repository.ingest_source(
            "run-1", "s1", [candidate(external_id="guid-A", title="A", summary="a")]
        )
        repository.start_run("run-2", CLOCK, configured_sources=1, enabled_sources=1)
        repository.ingest_source(
            "run-2", "s1", [candidate(url="https://e.com/b", title="B", summary="b")]
        )
        articles_before = db.table_counts()["articles"]

        repository.start_run("run-3", CLOCK, configured_sources=1, enabled_sources=1)
        summary = repository.ingest_source(
            "run-3",
            "s1",
            [candidate(external_id="guid-A", url="https://e.com/b", title="A", summary="a")],
        )

        assert summary.identity_conflicts == {
            IdentityConflictKind.MULTI_KEY_DIFFERENT_ENTITY.value: 1
        }
        assert (summary.new_articles, summary.new_observations) == (0, 0)
        assert db.table_counts()["articles"] == articles_before, "冲突条目不得新增任何行"
    finally:
        db.close()


def test_bf_run_001_a_stale_running_run_is_closed_by_recovery(tmp_path: Path) -> None:
    """BF-RUN-001：进程死在 ``running`` 上之后，恢复把它收尾成 ``failed`` + 结构化证据。"""
    db = migrated_copy(tmp_path, "runs.db")
    try:
        repository = Repository(db)
        repository.sync_sources(
            [FeedSource(source_id="s1", name="s1", feed_url="https://s1.invalid/feed")]
        )
        started = CLOCK - timedelta(hours=2)
        repository.start_run("killed-run", started, configured_sources=1, enabled_sources=1)
        row = db.conn.execute(
            "SELECT status, finished_at FROM crawl_runs WHERE run_id = 'killed-run'"
        ).fetchone()
        assert (row["status"], row["finished_at"]) == ("running", None)

        recovered = repository.recover_stale_runs(now=CLOCK, stale_after_seconds=3600)

        assert [item["run_id"] for item in recovered] == ["killed-run"]
        finished = db.conn.execute(
            "SELECT status, finished_at, failure_categories FROM crawl_runs"
            " WHERE run_id = 'killed-run'"
        ).fetchone()
        assert finished["status"] == "failed"
        assert finished["finished_at"] == format_ts(CLOCK)
        assert '"reason": "stale_running_on_startup"' in finished["failure_categories"]
        assert db.integrity_check() == "ok"
        assert db.foreign_key_check() == []
    finally:
        db.close()
