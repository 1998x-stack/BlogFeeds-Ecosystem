#!/usr/bin/env python3
"""真实信源审计（需求 13）。

对 **config/sources.yaml** 中的真实信源执行一轮完整采集，输出结构化 JSON 报告。
所有数值都来自真实运行，不做任何推测或补全。

用法::

    python3 scripts/live_audit.py                       # 全部启用信源
    python3 scripts/live_audit.py --limit 10            # 先小规模验证
    python3 scripts/live_audit.py --max-concurrency 8
    python3 scripts/live_audit.py --json-out docs/evidence/live-source-audit.json

说明
----
* 该脚本**不属于 CI 的必需依赖**（真实第三方站点不可靠），只在需要时手动运行。
* 失败原因按状态码分类统计，不会为了"好看"而删除失败信源。
* 数据库写入默认走临时目录，避免污染仓库内的 ``data/``；用 ``--persist`` 才写入真实库。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import statistics
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Dict

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "src"))

from blogfeeds.acquisition.service import AcquisitionPolicy  # noqa: E402
from blogfeeds.application.fetch_service import IngestionRunner  # noqa: E402
from blogfeeds.domain.config import Settings  # noqa: E402
from blogfeeds.domain.sources import SourceRegistry  # noqa: E402
from blogfeeds.domain.url_policy import UrlPolicy  # noqa: E402
from blogfeeds.storage.database import DEFAULT_DB_RELPATH, Database  # noqa: E402
from blogfeeds.storage.raw_store import DEFAULT_RAW_DIR_RELPATH, RawObjectStore  # noqa: E402


def build_runner(settings: Settings, persist: bool, policy: AcquisitionPolicy) -> IngestionRunner:
    registry = SourceRegistry.load(settings.base_dir / "config" / "sources.yaml")
    if persist:
        db_path = settings.base_dir / DEFAULT_DB_RELPATH
        raw_dir = settings.base_dir / DEFAULT_RAW_DIR_RELPATH
    else:
        tmp = Path(tempfile.mkdtemp(prefix="bf-live-audit-"))
        db_path = tmp / "audit.db"
        raw_dir = tmp / "raw"
    db = Database(db_path)
    db.migrate()
    return IngestionRunner(
        settings=settings,
        registry=registry,
        database=db,
        policy=policy,
        url_policy=UrlPolicy(),
        raw_store=RawObjectStore(raw_dir),
    )


def summarize(report, registry: SourceRegistry, elapsed: float) -> Dict[str, Any]:
    latencies = [r.elapsed_ms for r in report.source_results if r.elapsed_ms]
    counts = {r.source_id: len(r.entries) for r in report.source_results}
    published = [
        entry.published_at
        for r in report.source_results
        if r.inspection is not None
        for entry in r.inspection.entries
        if entry.published_at is not None
    ]
    return {
        "run_id": report.run_id,
        "configured_sources": report.configured_sources,
        "enabled_sources": report.enabled_sources,
        "attempted_sources": report.attempted_sources,
        "successful_sources": report.successful_sources,
        "not_modified_sources": report.not_modified_sources,
        "empty_sources": report.empty_sources,
        "failed_sources": report.failed_sources,
        "cancelled_sources": report.cancelled_sources,
        "new_articles": report.new_articles,
        "updated_articles": report.updated_articles,
        "duration_seconds": round(elapsed, 3),
        "reported_duration_seconds": report.duration_seconds,
        "peak_concurrency": report.peak_concurrency,
        "failure_categories": dict(sorted(report.failure_categories.items())),
        "latency_ms": {
            "count": len(latencies),
            "p50": statistics.median(latencies) if latencies else None,
            "p95": (sorted(latencies)[int(len(latencies) * 0.95) - 1] if latencies else None),
            "max": max(latencies) if latencies else None,
            "total": sum(latencies),
        },
        "entries_per_source": dict(sorted(counts.items())),
        "published_at_count": len(published),
        "published_at_range": (
            [min(published).isoformat(), max(published).isoformat()] if published else None
        ),
        "source_results": [
            {
                "source_id": r.source_id,
                "status": r.status.value,
                "http_status": r.http_status,
                "entries": len(r.entries),
                "elapsed_ms": r.elapsed_ms,
                "attempt_count": r.attempt_count,
                "error_code": r.error_code,
                "error_message": r.error_message,
                "final_url": r.final_url,
            }
            for r in report.source_results
        ],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="对真实信源做一轮采集审计")
    parser.add_argument("--limit", type=int, default=None, help="只审计前 N 个信源")
    parser.add_argument("--source", default=None, help="逗号分隔的 source_id 子集")
    parser.add_argument("--max-concurrency", type=int, default=8)
    parser.add_argument("--per-host", type=int, default=2)
    parser.add_argument("--timeout", type=float, default=15.0)
    parser.add_argument("--run-timeout", type=float, default=300.0)
    parser.add_argument("--max-attempts", type=int, default=3)
    parser.add_argument("--persist", action="store_true", help="写入仓库内 data/（默认临时目录）")
    parser.add_argument("--json-out", default=None, help="把报告写到该文件")
    ns = parser.parse_args(argv)

    settings = Settings.from_env()
    policy = AcquisitionPolicy(
        max_concurrency=ns.max_concurrency,
        per_host_concurrency=ns.per_host,
        request_timeout_seconds=ns.timeout,
        run_timeout_seconds=ns.run_timeout,
        max_attempts=ns.max_attempts,
    )
    runner = build_runner(settings, ns.persist, policy)

    selected = None
    if ns.source:
        wanted = [s.strip() for s in ns.source.split(",") if s.strip()]
        selected = [runner.registry.get(s) for s in wanted]
    elif ns.limit:
        selected = list(runner.registry.enabled())[: ns.limit]

    print(
        "live audit: configured=%d selected=%d concurrency=%d timeout=%.0fs"
        % (
            len(runner.registry),
            len(selected or runner.registry.enabled()),
            ns.max_concurrency,
            ns.timeout,
        ),
        file=sys.stderr,
    )
    started = time.monotonic()
    result = asyncio.run(runner.run(sources=selected))
    elapsed = time.monotonic() - started

    payload = summarize(result.report, runner.registry, elapsed)
    payload["baseline_sha"] = (
        __import__("subprocess")
        .run(
            ["git", "rev-parse", "HEAD"],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            check=False,
        )
        .stdout.strip()
        or None
    )
    payload["database"] = {
        "integrity": runner.db.integrity_check(),
        "foreign_keys": [list(row) for row in runner.db.foreign_key_check()],
        "counts": runner.db.table_counts(),
    }
    if ns.json_out:
        Path(ns.json_out).parent.mkdir(parents=True, exist_ok=True)
        Path(ns.json_out).write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        print("report -> %s" % ns.json_out, file=sys.stderr)

    print(
        json.dumps(
            {k: v for k, v in payload.items() if k != "source_results"},
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
