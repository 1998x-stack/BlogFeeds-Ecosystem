"""``fetch`` / ``extract`` / ``runs`` / ``articles`` / ``stats`` / ``doctor`` / ``export`` 子命令。

（``fetch`` / ``runs`` / ``articles`` / ``stats`` / ``doctor`` / ``export`` 来自 P1-D；
``extract`` 是 P2-B Task 7。）

CLI 契约
--------
* ``--json`` 时 **stdout 只有合法 JSON**；日志与人类可读信息全部走 stderr。
* 退出码沿用全局契约：0 成功 / 3 配置错误 / 4 部分失败 / 5 全部失败 / 6 内部错误。
* 不实现"假功能"：每个子命令都真正读写数据库或注册表。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

from .acquisition.service import AcquisitionPolicy
from .application.fetch_service import IngestionRunner
from .application.knowledge_service import (
    ExtractionBatchReport,
    extract_article,
    extract_ingested,
    extract_pending,
)
from .application.legacy_import import LegacyImportReport, import_legacy
from .domain import errors
from .domain.config import LEGACY_ROOT, Settings
from .domain.models import FetchStatus
from .domain.sources import FeedSource, SourceRegistry
from .domain.url_policy import UrlPolicy
from .runtime.logging import get_logger
from .storage.database import DEFAULT_DB_RELPATH, Database
from .storage.raw_store import DEFAULT_RAW_DIR_RELPATH, RawObjectStore
from .storage.repository import Repository

logger = get_logger("cli.fetch")


def config_path(settings: Settings) -> Path:
    from .domain.sources import DEFAULT_CONFIG_RELPATH

    return settings.base_dir / DEFAULT_CONFIG_RELPATH


def load_registry(settings: Settings, allow_private: bool = False) -> SourceRegistry:
    path = config_path(settings)
    return SourceRegistry.load(path, policy=_policy(allow_private))


def _policy(allow_private: bool) -> UrlPolicy:
    return UrlPolicy(allow_private_networks=allow_private)


def open_database(settings: Settings) -> Database:
    db = Database(settings.base_dir / DEFAULT_DB_RELPATH)
    db.migrate()
    return db


def _as_int(value: object) -> int:
    """把来源不确定的值安全转成 int（数据库行可能是 None/str）。"""
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, (int, float)):
        return int(value)
    if isinstance(value, str):
        try:
            return int(value)
        except ValueError:
            return 0
    return 0


def _emit(payload: Dict[str, Any], as_json: bool, lines: Sequence[str] = ()) -> None:
    if as_json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        for line in lines:
            print(line)


def exit_code_for_report(report: Any) -> int:
    """把采集报告映射为退出码（与 P0 契约一致）。"""
    if report.cancelled_sources and report.attempted_sources == report.cancelled_sources:
        return errors.EXIT_PARTIAL_FAILURE
    if report.failed_sources == 0:
        return errors.EXIT_OK
    if report.successful_sources or report.empty_sources or report.not_modified_sources:
        return errors.EXIT_PARTIAL_FAILURE
    return errors.EXIT_ALL_FAILED


def exit_code_for_extraction(report: ExtractionBatchReport) -> int:
    """把提取批次映射为退出码：只有"抛异常被隔离"才算进程失败。

    ``status=failed``（降级到摘要）与 ``status=skipped``（无正文也无摘要）是**提取结论**，
    不是命令失败：它们已如实写库，重跑也是同样的结果。空批次同样是成功。
    """
    if report.errors == 0:
        return errors.EXIT_OK
    return errors.EXIT_PARTIAL_FAILURE if report.processed else errors.EXIT_ALL_FAILED


def exit_code_for_legacy_import(report: LegacyImportReport) -> int:
    """把 legacy 导入报告映射为退出码：有未完成项就不是成功。

    * ``parse_errors == 0`` 且无 pending 信源 -> 0（全部可导入的条目都已入库）；
    * 否则 4：有文件/条目因结构不可解析或来源未注册而没进库，且已如实记录。
      ``missing_source`` 不是“数据丢了”——重跑一次就会导入（pending 的意义），
      但让它静默返回 0 会让“还有 5 个信源没导”永远没人看见。
    """
    if report.parse_errors == 0 and not report.pending_sources:
        return errors.EXIT_OK
    return errors.EXIT_PARTIAL_FAILURE


# ───────────────────────── fetch ─────────────────────────


def cmd_fetch(settings: Settings, ns: argparse.Namespace) -> int:
    registry = load_registry(
        settings, allow_private=bool(getattr(ns, "allow_private_networks", False))
    )
    selected: Optional[List[FeedSource]] = None

    if getattr(ns, "source", None):
        wanted = [s.strip() for s in str(ns.source).split(",") if s.strip()]
        selected = []
        for source_id in wanted:
            try:
                selected.append(registry.get(source_id))
            except KeyError:
                raise errors.CliUsageError(
                    "未知信源: %s（用 `sources list --json` 查看可用 ID）" % source_id
                ) from None
    if getattr(ns, "retry_failed", False):
        db = open_database(settings)
        from .storage.sqlite_state import SqliteStateStore

        store = SqliteStateStore(db)
        retryable = {
            FetchStatus.TIMEOUT.value,
            FetchStatus.NETWORK_ERROR.value,
            FetchStatus.HTTP_ERROR.value,
            FetchStatus.RATE_LIMITED.value,
            FetchStatus.TLS_ERROR.value,
        }
        pool = selected if selected is not None else list(registry.enabled())
        selected = [
            source
            for source in pool
            if (state := store.get(source.source_id)).consecutive_failures > 0
            or (state.last_status in retryable)
        ]
        db.close()
    if getattr(ns, "limit", None):
        base = selected if selected is not None else list(registry.enabled())
        selected = base[: int(ns.limit)]

    policy_path = settings.base_dir / "config" / "acquisition.yaml"
    policy = AcquisitionPolicy.load(policy_path)
    db = open_database(settings)
    raw_store = (
        None
        if getattr(ns, "no_raw", False)
        else RawObjectStore(settings.base_dir / DEFAULT_RAW_DIR_RELPATH)
    )
    runner = IngestionRunner(
        settings=settings,
        registry=registry,
        database=db,
        policy=policy,
        url_policy=UrlPolicy(
            allow_private_networks=bool(getattr(ns, "allow_private_networks", False))
        ),
        raw_store=raw_store,
    )
    try:
        result = asyncio.run(runner.run(sources=selected))
        extraction: Optional[ExtractionBatchReport] = None
        if getattr(ns, "extract", False):
            # 中文注释：只提**本轮刚入库**的版本；历史积压是 `extract --pending` 的职责。
            # 第二个事件循环是刻意的：run() 已经收尾（run 行写完），两段工作不共享 session。
            extraction = asyncio.run(
                extract_ingested(
                    Repository(db),
                    settings,
                    result.report.run_id,
                    policy=UrlPolicy(
                        allow_private_networks=bool(getattr(ns, "allow_private_networks", False))
                    ),
                )
            )
        payload = result.report.as_dict()
        payload["ingest"] = {
            "new_articles": result.ingest.new_articles,
            "updated_articles": result.ingest.updated_articles,
            "unchanged_articles": result.ingest.unchanged_articles,
            "new_observations": result.ingest.new_observations,
            "skipped_no_identity": result.ingest.skipped_no_identity,
        }
        if extraction is not None:
            # 中文注释：提取不改变 fetch 的退出码——那个码描述的是采集（契约已锁定）；
            # 提取的异常在 payload["extraction"]["errors"] 里可见。
            payload["extraction"] = extraction.as_dict()
        payload["database"] = {"integrity": db.integrity_check(), "counts": db.table_counts()}
        lines = [
            "run_id: %s" % result.report.run_id,
            "attempted=%d ok=%d empty=%d not_modified=%d failed=%d cancelled=%d"
            % (
                result.report.attempted_sources,
                result.report.successful_sources,
                result.report.empty_sources,
                result.report.not_modified_sources,
                result.report.failed_sources,
                result.report.cancelled_sources,
            ),
            "new_articles=%d updated_articles=%d unchanged=%d"
            % (
                result.ingest.new_articles,
                result.ingest.updated_articles,
                result.ingest.unchanged_articles,
            ),
            "duration=%.2fs peak_concurrency=%d"
            % (result.report.duration_seconds, result.report.peak_concurrency),
        ]
        if result.report.failure_categories:
            lines.append(
                "failure_categories: %s"
                % json.dumps(result.report.failure_categories, ensure_ascii=False)
            )
        if extraction is not None:
            lines.append(
                "extraction: processed=%d kept=%d errors=%d by_status=%s"
                % (
                    extraction.processed,
                    extraction.kept,
                    extraction.errors,
                    json.dumps(extraction.as_dict()["by_status"], ensure_ascii=False),
                )
            )
        _emit(payload, bool(ns.json), lines)
        if not ns.json:
            print("\n退出码将由失败统计决定。", file=sys.stderr)
        return exit_code_for_report(result.report)
    finally:
        db.close()


# ───────────────────────── extract（P2-B Task 7）─────────────────────────


def cmd_extract(settings: Settings, ns: argparse.Namespace) -> int:
    """``extract --pending`` / ``extract --article ID``：正文提取（唯一入口是应用层）。

    契约：

    * ``--json`` 时 stdout 只有一份 JSON（``processed`` / ``by_status`` / ``by_quality`` /
      ``kept`` / ``errors``），进度日志走 stderr；
    * **空批次是成功**（退出码 0）——"没有待提取的版本"不是错误；
    * ``status=failed`` / ``skipped`` 是提取**结论**（降级到摘要 / 无正文可提），不是进程失败；
      只有抛异常被隔离掉的条数（``errors``）会映成退出码 4 / 5（见 ``exit_code_for_extraction``）；
    * ``--article`` 指向不存在的文章是用法错误（退出码 2），与 ``runs show`` 的口径一致。

    ``--pending`` 可续跑：处理过的版本会写终态，下一次同样的 ``--limit`` 拿到的是下一批。
    """
    db = open_database(settings)
    try:
        repository = Repository(db)
        policy = UrlPolicy(
            allow_private_networks=bool(getattr(ns, "allow_private_networks", False))
        )
        article_id = getattr(ns, "article", None)
        if article_id is not None:
            report = asyncio.run(
                extract_article(repository, settings, int(article_id), policy=policy)
            )
            if report is None:
                _emit(
                    {"ok": False, "error": "article_not_found", "article_id": int(article_id)},
                    bool(ns.json),
                    ["未找到文章: %s" % article_id],
                )
                return errors.EXIT_USAGE
        else:
            report = asyncio.run(
                extract_pending(
                    repository,
                    settings,
                    policy=policy,
                    limit=getattr(ns, "limit", None),
                )
            )
        payload: Dict[str, Any] = {"ok": True, **report.as_dict()}
        lines = [
            "processed=%d kept=%d errors=%d" % (report.processed, report.kept, report.errors),
            "by_status: %s" % json.dumps(payload["by_status"], ensure_ascii=False),
            "by_quality: %s" % json.dumps(payload["by_quality"], ensure_ascii=False),
        ]
        _emit(payload, bool(ns.json), lines)
        return exit_code_for_extraction(report)
    finally:
        db.close()


# ───────────────────── migrate legacy（P2-B Task 6）────────────────────────


def cmd_migrate_legacy(settings: Settings, ns: argparse.Namespace) -> int:
    """``migrate legacy [--dry-run]``：把 ``legacy/`` 的 Markdown 快照导入同一套实体。

    契约：

    * ``--json`` 时 stdout 只有一份 JSON（:meth:`LegacyImportReport.as_dict`），日志走 stderr；
    * ``--dry-run`` **不写任何导入数据**（文章/版本/观察/账本）、``legacy/`` 只读：它在真库的
      ``VACUUM INTO`` 影子副本上跑同一套导入代码，所以报告数字与真跑逐字段一致（不是估算）；
    * 两种模式都先把注册表快照写进 ``sources``（与 ``fetch`` 同一入口）：导入的身份作用域、
      ``missing_source`` 判定与 ``articles.source_id`` 外键都以它为准。这份快照是**配置镜像**，
      不是导入数据；--dry-run 也做，否则它只能把信源全报成未注册，报告就失去意义（子命令本来就
      会创建/迁移数据库文件）；
    * 幂等：第二次运行 ``records_imported`` / ``versions_inserted`` 都是 0。
    """
    dry_run = bool(getattr(ns, "dry_run", False))
    db = open_database(settings)
    try:
        repository = Repository(db)
        repository.sync_sources(load_registry(settings).all())
        report = import_legacy(settings.base_dir / LEGACY_ROOT, repository, dry_run=dry_run)
        payload: Dict[str, Any] = {"ok": True, **report.as_dict()}
        lines = [
            "run_id: %s%s" % (report.run_id, "  (dry-run)" if report.dry_run else ""),
            "files=%d parsed=%d records=%d accepted=%d imported=%d versions=%d"
            % (
                report.files_discovered,
                report.files_parsed,
                report.records_discovered,
                report.records_accepted,
                report.records_imported,
                report.versions_inserted,
            ),
            "deduplicated=%d skipped=%d %s"
            % (
                report.records_deduplicated,
                report.records_skipped,
                json.dumps(report.as_dict()["skipped_by_reason"], ensure_ascii=False),
            ),
            "missing_timestamps=%d/%d（Markdown 里没有发布时间，published_at 一律 NULL）"
            % (report.missing_timestamps, report.records_accepted),
            "parse_errors=%d identity_conflicts=%d pending_sources=%s"
            % (
                report.parse_errors,
                report.identity_conflicts,
                json.dumps(report.as_dict()["pending_sources"], ensure_ascii=False),
            ),
        ]
        _emit(payload, bool(ns.json), lines)
        return exit_code_for_legacy_import(report)
    finally:
        db.close()


# ───────────────────────── runs / articles / stats ─────────────────────────


def cmd_runs_list(settings: Settings, ns: argparse.Namespace) -> int:
    db = open_database(settings)
    try:
        repository = Repository(db)
        rows = repository.list_runs(limit=int(getattr(ns, "limit", 20) or 20))
        _emit(
            {"ok": True, "count": len(rows), "runs": rows},
            bool(ns.json),
            [
                "%-28s %-10s attempted=%s failed=%s new=%s"
                % (
                    r["run_id"],
                    r["status"],
                    r["attempted_sources"],
                    r["failed_sources"],
                    r["new_articles"],
                )
                for r in rows
            ]
            or ["(no runs yet)"],
        )
        return errors.EXIT_OK
    finally:
        db.close()


def cmd_runs_show(settings: Settings, ns: argparse.Namespace) -> int:
    db = open_database(settings)
    try:
        repository = Repository(db)
        run = repository.get_run(ns.run_id)
        if run is None:
            payload = {"ok": False, "error": "run_not_found", "run_id": ns.run_id}
            _emit(payload, bool(ns.json), ["未找到运行: %s" % ns.run_id])
            return errors.EXIT_USAGE
        attempts = repository.run_attempts(ns.run_id)
        articles = repository.list_articles(limit=200, run_id=ns.run_id, new_only=True)
        payload = {"ok": True, "run": run, "attempts": attempts, "new_articles": articles}
        lines = [
            "run_id: %s  status=%s  duration_ms=%s"
            % (run["run_id"], run["status"], run["duration_ms"]),
            "attempted=%s ok=%s not_modified=%s empty=%s failed=%s cancelled=%s"
            % (
                run["attempted_sources"],
                run["successful_sources"],
                run["not_modified_sources"],
                run["empty_sources"],
                run["failed_sources"],
                run["cancelled_sources"],
            ),
            "new_articles=%s updated=%s" % (run["new_articles"], run["updated_articles"]),
            "failure_categories=%s" % run["failure_categories"],
            "attempts=%d new_articles_rows=%d" % (len(attempts), len(articles)),
        ]
        _emit(payload, bool(ns.json), lines)
        return errors.EXIT_OK
    finally:
        db.close()


def cmd_articles_list(settings: Settings, ns: argparse.Namespace) -> int:
    db = open_database(settings)
    try:
        repository = Repository(db)
        rows = repository.list_articles(
            limit=int(getattr(ns, "limit", 50) or 50),
            new_only=bool(getattr(ns, "new", False)),
            source_id=getattr(ns, "source", None),
            run_id=getattr(ns, "run", None),
        )
        _emit(
            {"ok": True, "count": len(rows), "articles": rows},
            bool(ns.json),
            ["%s  %s  %s" % (r["first_seen_at"], r["source_id"], r["title"]) for r in rows]
            or ["(no articles yet)"],
        )
        return errors.EXIT_OK
    finally:
        db.close()


def cmd_articles_audit_identity(settings: Settings, ns: argparse.Namespace) -> int:
    """只读审计：列出身份不稳定的存量文章（gotchas G35）。

    **不改动任何行**：存量里的重复文章怎么处置（人工合并/删除/保留）是人的决定，
    这里只把计数、按信源分布与样本摆出来，并明确宣告 ``read_only=True``。
    """
    db = open_database(settings)
    try:
        audit = Repository(db).audit_identity(limit=int(getattr(ns, "limit", 20) or 20))
        payload: Dict[str, Any] = {"ok": True, **audit}
        lines = [
            "total_articles=%d unstable_articles=%d（只读审计，未改动任何行）"
            % (audit["total_articles"], audit["unstable_articles"]),
        ]
        lines += [
            "  %-40s %d" % (row["source_id"], row["unstable_articles"])
            for row in audit["by_source"]
        ]
        lines += [
            "  article %s  %s  %s" % (row["article_id"], row["source_id"], row["title"])
            for row in audit["samples"]
        ]
        _emit(payload, bool(ns.json), lines)
        return errors.EXIT_OK
    finally:
        db.close()


def cmd_stats(settings: Settings, ns: argparse.Namespace) -> int:
    db = open_database(settings)
    try:
        repository = Repository(db)
        stats = repository.stats()
        payload = {"ok": True, **stats}
        _emit(
            payload,
            bool(ns.json),
            ["%s=%s" % (k, v) for k, v in stats["table_counts"].items()]
            + [
                "published_at_range=%s"
                % json.dumps(stats["published_at_range"], ensure_ascii=False)
            ],
        )
        return errors.EXIT_OK
    finally:
        db.close()


# ───────────────────────── doctor ─────────────────────────


def cmd_doctor(settings: Settings, ns: argparse.Namespace) -> int:
    """环境/配置/数据库自检（``--json`` 输出结构化结果）。"""
    checks: List[Dict[str, Any]] = []

    def add(name: str, ok: bool, detail: str) -> None:
        checks.append({"check": name, "ok": ok, "detail": detail})

    import platform
    import sys as _sys

    add("python", _sys.version_info >= (3, 9), platform.python_version())

    try:
        registry = load_registry(
            settings, allow_private=bool(getattr(ns, "allow_private_networks", False))
        )
        add(
            "sources",
            len(registry) > 0,
            "total=%d enabled=%d" % (len(registry), len(registry.enabled())),
        )
    except Exception as exc:
        add("sources", False, str(exc)[:200])
        registry = None

    acq_path = settings.base_dir / "config" / "acquisition.yaml"
    try:
        policy = AcquisitionPolicy.load(acq_path)
        add(
            "acquisition_config",
            True,
            "max_concurrency=%d max_attempts=%d" % (policy.max_concurrency, policy.max_attempts),
        )
    except Exception as exc:
        add("acquisition_config", False, str(exc)[:200])

    try:
        db = open_database(settings)
        integrity = db.integrity_check()
        fk = db.foreign_key_check()
        add("db_integrity", integrity == "ok", integrity)
        add("db_foreign_keys", not fk, "%d violations" % len(fk))
        add("db_path", True, str(settings.base_dir / DEFAULT_DB_RELPATH))
        db.close()
    except Exception as exc:
        add("db_integrity", False, str(exc)[:200])

    raw_dir = settings.base_dir / DEFAULT_RAW_DIR_RELPATH
    try:
        raw_dir.mkdir(parents=True, exist_ok=True)
        probe = raw_dir / ".write-probe"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        add("data_writable", True, str(raw_dir))
    except OSError as exc:
        add("data_writable", False, str(exc)[:200])

    ok = all(check["ok"] for check in checks)
    payload = {"ok": ok, "checks": checks, "generated_at": datetime.now(timezone.utc).isoformat()}
    _emit(
        payload,
        bool(ns.json),
        ["[%s] %-20s %s" % ("OK" if c["ok"] else "FAIL", c["check"], c["detail"]) for c in checks],
    )
    return errors.EXIT_OK if ok else errors.EXIT_CONFIG


# ───────────────────────── export ─────────────────────────


def cmd_export(settings: Settings, ns: argparse.Namespace) -> int:
    """导出文章为 Markdown 或 JSON（默认 stdout）。"""
    db = open_database(settings)
    try:
        repository = Repository(db)
        rows = repository.list_articles(
            limit=int(getattr(ns, "limit", 500) or 500),
            source_id=getattr(ns, "source", None),
        )
        fmt = (getattr(ns, "format", "markdown") or "markdown").lower()
        if fmt == "json":
            text = json.dumps(
                {"ok": True, "count": len(rows), "articles": rows}, ensure_ascii=False, indent=2
            )
        else:
            lines = ["# BlogFeeds Articles", "", "共 %d 篇" % len(rows), ""]
            for row in rows:
                published = row["published_at"] or "unknown"
                lines.append(
                    "- [%s](%s) — %s (%s)"
                    % (row["title"], row["canonical_url"] or "", row["source_id"], published)
                )
            text = "\n".join(lines) + "\n"
        out = getattr(ns, "out", None)
        if out:
            Path(out).write_text(text, encoding="utf-8")
            print("exported %d articles -> %s" % (len(rows), out), file=sys.stderr)
        else:
            print(text)
        return errors.EXIT_OK
    finally:
        db.close()


# ───────────────────────── sources health ─────────────────────────


def cmd_sources_health(settings: Settings, ns: argparse.Namespace) -> int:
    """每个信源的可追踪运行状态（来自 source_state 与最近一次尝试）。"""
    from .storage.sqlite_state import SqliteStateStore

    registry = load_registry(
        settings, allow_private=bool(getattr(ns, "allow_private_networks", False))
    )
    db = open_database(settings)
    try:
        store = SqliteStateStore(db)
        rows = []
        for source in registry.all():
            state = store.get(source.source_id)
            rows.append(
                {
                    "source_id": source.source_id,
                    "enabled": source.enabled,
                    "enabled_in_db": None,
                    "last_status": state.last_status,
                    "consecutive_failures": state.consecutive_failures,
                    "last_checked_at": state.last_checked_at.isoformat()
                    if state.last_checked_at
                    else None,
                    "last_success_at": state.last_success_at.isoformat()
                    if state.last_success_at
                    else None,
                    "has_etag": bool(state.etag),
                }
            )
        total = len(rows)
        never_checked = sum(1 for r in rows if r["last_status"] is None)
        failing = sum(1 for r in rows if _as_int(r.get("consecutive_failures")) > 0)
        healthy = sum(1 for r in rows if r["last_status"] in (None, "ok", "empty", "not_modified"))
        payload: Dict[str, Any] = {
            "ok": True,
            "total": total,
            "never_checked": never_checked,
            "failing": failing,
            "healthy": healthy,
            "sources": rows,
        }
        lines = ["total=%d never_checked=%d failing=%d" % (total, never_checked, failing)]
        lines += [
            "%-40s %-14s failures=%d"
            % (r["source_id"], r["last_status"], _as_int(r.get("consecutive_failures")))
            for r in rows
            if _as_int(r.get("consecutive_failures")) > 0
        ]
        _emit(payload, bool(ns.json), lines)
        return errors.EXIT_OK
    finally:
        db.close()


DISPATCH = {
    ("fetch", None): cmd_fetch,
    ("extract", None): cmd_extract,
    ("migrate", "legacy"): cmd_migrate_legacy,
    ("runs", "list"): cmd_runs_list,
    ("runs", "show"): cmd_runs_show,
    ("articles", "list"): cmd_articles_list,
    ("articles", "audit-identity"): cmd_articles_audit_identity,
    ("stats", None): cmd_stats,
    ("doctor", None): cmd_doctor,
    ("export", None): cmd_export,
    ("sources", "health"): cmd_sources_health,
}
