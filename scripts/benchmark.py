#!/usr/bin/env python3
"""采集引擎基准与故障注入（需求 14）。

在**本地可控 HTTP server** 上做可重复的对比实验，而不是拿真实站点当基准
（真实站点的延迟与可用性不可控，无法得出可信结论）。

场景
----
1. 串行基线（max_concurrency=1）
2. 并发 4
3. 并发 8
4. 长尾延迟（少量请求慢 1.5s）
5. 30% 请求失败（5xx）
6. 50% 请求失败
7. 100% 请求失败
8. 运行中断（时间预算耗尽）
9. 数据库事务失败（注入异常，验证回滚）
10. 原始文件写入失败（只读目录，验证降级）

输出：总耗时、请求延迟 P50/P95、峰值并发、重试次数、错误数、
数据库完整性、资源泄漏（未关闭 session / 文件描述符增长）、已知瓶颈。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import resource
import statistics
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "src"))
sys.path.insert(0, str(REPO_ROOT / "tests"))

from acq_server import AcqServer  # noqa: E402
from blogfeeds.acquisition.service import AcquisitionPolicy, AcquisitionService  # noqa: E402
from blogfeeds.acquisition.state import InMemoryStateStore  # noqa: E402
from blogfeeds.application.fetch_service import IngestionRunner  # noqa: E402
from blogfeeds.domain.config import Settings  # noqa: E402
from blogfeeds.domain.sources import FeedSource, SourceRegistry  # noqa: E402
from blogfeeds.domain.url_policy import UrlPolicy  # noqa: E402
from blogfeeds.storage.database import Database  # noqa: E402
from blogfeeds.storage.raw_store import RawObjectStore  # noqa: E402


def git_head(root: Path) -> str:
    """返回 ``root`` 所在仓库的 HEAD sha；不可用（非 git 仓库、无子进程）时返回 ``unknown``。

    Args:
        root: 仓库根目录。

    Returns:
        40 位提交 sha，或 ``"unknown"``。
    """
    try:
        result = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            check=True,
        )
    except (OSError, subprocess.CalledProcessError):
        return "unknown"
    return result.stdout.strip() or "unknown"


def settings_for(tmp: Path) -> Settings:
    return Settings.from_env(
        environ={
            "BLOG_FEEDS_BASE_DIR": str(tmp),
            "BLOG_FEEDS_HTTP_TIMEOUT": "10",
            "BLOG_FEEDS_LOG_LEVEL": "ERROR",
        }
    )


def sources_for(server: AcqServer, paths: List[str], prefix: str = "bench") -> SourceRegistry:
    """构造信源；URL 加唯一 query（feed_url 在配置与数据库里都有唯一约束）。"""
    return SourceRegistry(
        [
            FeedSource(
                source_id="%s-%03d" % (prefix, i),
                name="s%d" % i,
                feed_url=server.url(path) + ("&" if "?" in path else "?") + "i=%d" % i,
            )
            for i, path in enumerate(paths)
        ]
    )


def measure(report, elapsed: float) -> Dict[str, Any]:
    latencies = [r.elapsed_ms for r in report.source_results if r.elapsed_ms]
    retries = sum(max(0, r.attempt_count - 1) for r in report.source_results)
    return {
        "duration_seconds": round(elapsed, 3),
        "attempted": report.attempted_sources,
        "ok": report.successful_sources,
        "empty": report.empty_sources,
        "failed": report.failed_sources,
        "cancelled": report.cancelled_sources,
        "peak_concurrency": report.peak_concurrency,
        "retries": retries,
        "errors": report.failed_sources,
        "failure_categories": dict(sorted(report.failure_categories.items())),
        "latency_ms": {
            "count": len(latencies),
            "p50": statistics.median(latencies) if latencies else None,
            "p95": (sorted(latencies)[int(len(latencies) * 0.95) - 1] if latencies else None),
            "max": max(latencies) if latencies else None,
        },
    }


async def run_acquire(server: AcqServer, tmp: Path, paths: List[str], **policy) -> Dict[str, Any]:
    service = AcquisitionService(
        settings=settings_for(tmp),
        registry=sources_for(server, paths),
        policy=AcquisitionPolicy(**policy),
        url_policy=UrlPolicy(allowed_hosts=["127.0.0.1"]),
        state_store=InMemoryStateStore(),
        rng=__import__("random").Random(0),
    )
    started = time.monotonic()
    report = await service.run()
    return measure(report, time.monotonic() - started)


async def run_ingest(server: AcqServer, tmp: Path, paths: List[str], **policy) -> Dict[str, Any]:
    db = Database(tmp / "bench.db")
    db.migrate()
    runner = IngestionRunner(
        settings=settings_for(tmp),
        registry=sources_for(server, paths),
        database=db,
        policy=AcquisitionPolicy(**policy),
        url_policy=UrlPolicy(allowed_hosts=["127.0.0.1"]),
        raw_store=RawObjectStore(tmp / "raw"),
    )
    started = time.monotonic()
    result = await runner.run()
    payload = measure(result.report, time.monotonic() - started)
    payload["new_articles"] = result.ingest.new_articles
    payload["db_integrity"] = db.integrity_check()
    payload["db_foreign_keys"] = len(db.foreign_key_check())
    payload["db_counts"] = db.table_counts()
    db.close()
    return payload


def open_fds() -> int:
    try:
        return len(os.listdir("/proc/self/fd"))  # Linux
    except OSError:
        import subprocess

        out = subprocess.run(
            ["lsof", "-p", str(os.getpid())], capture_output=True, text=True, check=False
        ).stdout
        return max(0, len(out.splitlines()) - 1)  # macOS 近似值


def peak_rss_mb() -> float:
    usage = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return round(usage / (1024 * 1024), 1) if sys.platform == "darwin" else round(usage / 1024, 1)


async def scenario_matrix(tmp: Path) -> Dict[str, Any]:
    results: Dict[str, Any] = {}
    total = 40
    with AcqServer() as server:
        base = ["/ok.xml"] * total

        async def quick(name: str, paths: List[str], **policy: Any) -> None:
            """跑一个场景并记录结果。"""
            results[name] = await run_acquire(server, tmp, paths, **policy)

        results["serial_baseline"] = await run_acquire(
            server, tmp, base, max_concurrency=1, per_host_concurrency=1
        )
        results["concurrency_4"] = await run_acquire(
            server, tmp, base, max_concurrency=4, per_host_concurrency=4
        )
        results["concurrency_8"] = await run_acquire(
            server, tmp, base, max_concurrency=8, per_host_concurrency=8
        )

        # 真实收益只在"有延迟"时体现：本地 server 无延迟时并发几乎没有加速空间，
        # 因此额外加一组 200ms 固定延迟的对照（这才是并发真正要解决的问题）。
        slow200 = ["/slow?ms=200"] * total
        await quick("latency200_serial", slow200, max_concurrency=1, per_host_concurrency=1)
        await quick("latency200_concurrency_8", slow200, max_concurrency=8, per_host_concurrency=8)

        long_tail = ["/slow?ms=1500" if i % 10 == 0 else "/ok.xml" for i in range(total)]
        results["long_tail_10pct"] = await run_acquire(
            server, tmp, long_tail, max_concurrency=8, per_host_concurrency=8
        )

        mixed30 = ["/500" if i % 10 < 3 else "/ok.xml" for i in range(total)]
        results["failure_30pct"] = await run_acquire(
            server, tmp, mixed30, max_concurrency=8, per_host_concurrency=8
        )

        mixed50 = ["/500" if i % 10 < 5 else "/ok.xml" for i in range(total)]
        results["failure_50pct"] = await run_acquire(
            server, tmp, mixed50, max_concurrency=8, per_host_concurrency=8, max_attempts=1
        )

        await quick(
            "failure_100pct",
            ["/500"] * total,
            max_concurrency=8,
            per_host_concurrency=8,
            max_attempts=1,
        )

        slow_all = ["/slow?ms=3000"] * total
        results["run_interrupted"] = await run_acquire(
            server,
            tmp,
            slow_all,
            max_concurrency=8,
            per_host_concurrency=8,
            run_timeout_seconds=0.5,
            max_attempts=1,
        )

        # 数据库事务失败注入
        db = Database(tmp / "rollback.db")
        db.migrate()
        rollback = "not_triggered"
        try:
            with db.transaction() as conn:
                conn.execute(
                    "INSERT INTO sources(source_id,name,feed_url,synced_at)"
                    " VALUES ('x','x','u','t')"
                )
                raise RuntimeError("injected failure")
        except RuntimeError:
            pass
        rollback = "rolled_back" if db.table_counts()["sources"] == 0 else "dirty"
        results["db_transaction_failure"] = {"result": rollback, "integrity": db.integrity_check()}
        db.close()

        # 原始文件写入失败
        blocked = tmp / "blocked"
        blocked.write_text("this is a file, not a dir", encoding="utf-8")
        store = RawObjectStore(blocked / "raw")
        write_result = "unexpected_success"
        try:
            store.put(b"payload")
        except OSError:
            write_result = "raised_oserror"
        except Exception as exc:
            write_result = "raised_%s" % type(exc).__name__
        results["raw_write_failure"] = {"result": write_result}

    return results


async def ingestion_benchmark(tmp: Path) -> Dict[str, Any]:
    """E2E（采集 + 入库）吞吐，验证写阶段不是瓶颈。"""
    with AcqServer() as server:
        return await run_ingest(
            server, tmp, ["/ok.xml"] * 20, max_concurrency=8, per_host_concurrency=8
        )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="采集引擎基准与故障注入")
    parser.add_argument("--json-out", default=None)
    ns = parser.parse_args(argv)

    tmp = Path(tempfile.mkdtemp(prefix="bf-bench-"))
    fd_before = open_fds()
    started = time.monotonic()
    scenarios = asyncio.run(scenario_matrix(tmp))
    ingest = asyncio.run(ingestion_benchmark(tmp))
    elapsed = time.monotonic() - started
    fd_after = open_fds()

    payload = {
        # 产物溯源：读者要能分辨这份数字量的是哪棵树、什么时候量的
        "head": git_head(REPO_ROOT),
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "environment": {
            "python": sys.version.split()[0],
            "platform": sys.platform,
            "cpu_count": os.cpu_count(),
            "total_scenarios_seconds": round(elapsed, 3),
        },
        "scenarios": scenarios,
        "ingestion": ingest,
        "resources": {
            "open_fds_before": fd_before,
            "open_fds_after": fd_after,
            "fd_growth": fd_after - fd_before,
            "peak_rss_mb": peak_rss_mb(),
        },
        "notes": [
            "所有场景均在本地 127.0.0.1 fixture server 上运行，网络延迟≈0，",
            "因此结果只反映引擎自身的并发/重试/写库开销，不代表真实外网性能。",
            "latency 只统计实际请求耗时，不含信号量排队时间。",
        ],
    }
    if ns.json_out:
        Path(ns.json_out).parent.mkdir(parents=True, exist_ok=True)
        Path(ns.json_out).write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        print("benchmark -> %s" % ns.json_out, file=sys.stderr)

    header = "%-24s %8s %6s %6s %7s %9s %9s" % (
        "scenario",
        "sec",
        "ok",
        "fail",
        "peak",
        "p50_ms",
        "p95_ms",
    )
    print(header)
    print("-" * len(header))
    for name, data in scenarios.items():
        if "duration_seconds" in data:
            print(
                "%-26s %8.2f %5d %5d %6d %7d %8s %8s"
                % (
                    name,
                    data["duration_seconds"],
                    data["ok"],
                    data["failed"],
                    data["cancelled"],
                    data["peak_concurrency"],
                    data["latency_ms"]["p50"],
                    data["latency_ms"]["p95"],
                )
            )
        else:
            print("%-26s %s" % (name, json.dumps(data, ensure_ascii=False)))
    print(
        "\ningestion: duration=%.2fs new_articles=%s integrity=%s fk=%s fd_growth=%d"
        % (
            ingest["duration_seconds"],
            ingest.get("new_articles"),
            ingest.get("db_integrity"),
            ingest.get("db_foreign_keys"),
            fd_after - fd_before,
        )
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
