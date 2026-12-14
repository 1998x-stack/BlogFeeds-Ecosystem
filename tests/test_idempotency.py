"""可重复性（幂等）回归测试。

覆盖 P0 缺陷 D9（重复执行产生不一致结果）。
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

from blogfeeds.domain.url_policy import UrlPolicy
from blogfeeds.legacy_pipeline import core, index
from conftest import exports_dir, make_settings


def _seed_summary(repo: Path, folder: str, date: str, count: int = 2) -> None:
    daily = exports_dir(repo) / folder / "Daily"
    daily.mkdir(parents=True, exist_ok=True)
    lines = ["# %s Daily Summary - %s" % (folder, date), ""]
    lines += ["- [e%d](https://example.invalid/%d)" % (i, i) for i in range(count)]
    (daily / ("summary_%s.md" % date)).write_text("\n".join(lines) + "\n", encoding="utf-8")


def test_deterministic_index_bytes_are_stable(mini_repo: Path) -> None:
    """确定性模式下，同一输入两次生成的 index.json 必须逐字节相同。"""
    _seed_summary(mini_repo, "fixture-a.com", "2026-06-19")
    settings = make_settings(mini_repo, BLOG_FEEDS_DETERMINISTIC="1")
    first = index.build(settings, "2026-06-19")
    assert first is not None
    payload_first = (exports_dir(mini_repo) / "index.json").read_bytes()
    document = json.loads(payload_first)
    # 仅比较字节在同一秒内可能"碰巧相同"，因此必须直接锁定确定性语义
    assert document["metadata"]["generated_at"] == "2026-06-19T00:00:00+08:00"
    assert document["metadata"]["generated_at_source"] == "fixed"

    second = index.build(settings, "2026-06-19")
    assert second is not None
    payload_second = (exports_dir(mini_repo) / "index.json").read_bytes()
    assert payload_first == payload_second


def test_full_pipeline_is_idempotent(mini_repo: Path, local_url_policy: UrlPolicy) -> None:
    """同一日期跑两次，产物内容必须完全一致（确定性模式）。"""
    settings = make_settings(mini_repo, BLOG_FEEDS_DETERMINISTIC="1")

    def snapshot() -> dict:
        return {
            path.relative_to(mini_repo).as_posix(): path.read_bytes()
            for path in sorted(mini_repo.rglob("*"))
            if path.is_file()
        }

    first_report = asyncio.run(
        core.run_async(
            settings,
            fetcher_chain=["direct"],
            run_date="2026-06-19",
            url_policy=local_url_policy,
        )
    )
    first = snapshot()
    second_report = asyncio.run(
        core.run_async(
            settings,
            fetcher_chain=["direct"],
            run_date="2026-06-19",
            url_policy=local_url_policy,
        )
    )
    second = snapshot()

    assert first == second
    assert first_report.succeeded == second_report.succeeded
    assert first_report.failed == second_report.failed


def test_index_content_is_stable_across_clock_changes(mini_repo: Path) -> None:
    """非确定性模式下 generated_at 会变，但统计与 blogs 内容必须稳定。"""
    _seed_summary(mini_repo, "fixture-a.com", "2026-06-19")
    settings = make_settings(mini_repo)
    index.build(settings, "2026-06-19")
    first = json.loads((exports_dir(mini_repo) / "index.json").read_text(encoding="utf-8"))
    index.build(settings, "2026-06-19")
    second = json.loads((exports_dir(mini_repo) / "index.json").read_text(encoding="utf-8"))

    assert first["blogs"] == second["blogs"]
    first_meta = dict(first["metadata"])
    second_meta = dict(second["metadata"])
    first_meta.pop("generated_at")
    second_meta.pop("generated_at")
    assert first_meta == second_meta


def test_blog_order_is_sorted(mini_repo: Path, local_url_policy: UrlPolicy) -> None:
    settings = make_settings(mini_repo)
    asyncio.run(
        core.run_async(
            settings,
            fetcher_chain=["direct"],
            run_date="2026-06-19",
            url_policy=local_url_policy,
        )
    )
    document = json.loads((exports_dir(mini_repo) / "index.json").read_text(encoding="utf-8"))
    keys = list(document["blogs"])
    assert keys == sorted(keys)
