"""日期贯穿与统计口径回归测试。

覆盖 P0 缺陷：
  * D3 指定日期未传递给保存函数（summary 写成"导入时日期"）
  * D8 统计数据与日期不一致（统计"最新 summary"而非"请求日期"）
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

from blogfeeds.domain.config import Settings
from blogfeeds.domain.url_policy import UrlPolicy
from blogfeeds.legacy_pipeline import combined, core, index, storage
from conftest import exports_dir, make_settings, write_source


def _run(settings: Settings, run_date: str, url_policy: UrlPolicy) -> object:
    """跑一轮 legacy 抓取；策略由调用方显式给出（默认策略会拒绝本地 fixture 主机）。"""
    return asyncio.run(
        core.run_async(settings, fetcher_chain=["direct"], run_date=run_date, url_policy=url_policy)
    )


def test_summary_file_uses_requested_date(mini_repo: Path, local_url_policy: UrlPolicy) -> None:
    """D3：--date 必须贯穿到 summary 文件名，而不是"导入时刻的今天"。"""
    settings = make_settings(mini_repo)
    _run(settings, "2026-01-01", local_url_policy)
    daily = exports_dir(mini_repo) / "fixture-a.com" / "Daily"
    assert (daily / "summary_2026-01-01.md").is_file()
    names = sorted(p.name for p in daily.iterdir())
    assert names == ["summary_2026-01-01.md"], "产生了非请求日期的 summary: %s" % names


def test_combined_uses_requested_date_and_is_not_empty(
    mini_repo: Path, local_url_policy: UrlPolicy
) -> None:
    """D3 的下游影响：combined_raw 与 summary 必须同一天，且内容非空。"""
    settings = make_settings(mini_repo)
    _run(settings, "2026-01-01", local_url_policy)
    combined_path = exports_dir(mini_repo) / "combined_raw_2026-01-01.md"
    assert combined_path.is_file()
    body = combined_path.read_text(encoding="utf-8")
    assert "2026-01-01" in body
    assert "Entry One" in body


def test_combined_skips_when_no_summary_for_date(mini_repo: Path) -> None:
    """保护性约束：当天没有 summary 时不得写出空 combined（避免覆盖历史）。"""
    settings = make_settings(mini_repo)
    existing = exports_dir(mini_repo) / "combined_raw_2026-06-19.md"
    existing.parent.mkdir(parents=True, exist_ok=True)
    existing.write_text("# 历史内容\n", encoding="utf-8")
    written = combined.build(settings, "2026-01-01")
    assert written == 0
    assert existing.read_text(encoding="utf-8") == "# 历史内容\n"


def test_index_stats_are_bound_to_requested_date(tmp_path: Path) -> None:
    """D8：entries 统计必须是"请求日期"的那一份，而不是"最新的一份"。"""
    base = tmp_path / "repo"
    base.mkdir()
    write_source(base, "fixture-a.com", "http://example.invalid/feed.xml")
    daily = exports_dir(base) / "fixture-a.com" / "Daily"
    daily.mkdir(parents=True, exist_ok=True)
    for date, count in (("2026-01-01", 2), ("2026-06-19", 5)):
        lines = ["# fixture-a.com Daily Summary - %s" % date, ""]
        lines += ["- [e%d](https://example.invalid/%d)" % (i, i) for i in range(count)]
        (daily / ("summary_%s.md" % date)).write_text("\n".join(lines) + "\n", encoding="utf-8")

    settings = make_settings(base)
    index.build(settings, "2026-01-01", now=None)
    document = json.loads((exports_dir(base) / "index.json").read_text(encoding="utf-8"))

    meta = document["metadata"]
    assert meta["run_date"] == "2026-01-01"
    assert meta["total_entries_on_date"] == 2, "统计到了错误日期"
    assert meta["sources_with_data_on_date"] == 1
    blog = document["blogs"]["fixture-a.com"]
    assert blog["entries_on_date"] == 2
    assert blog["latest_date"] == "2026-06-19"  # 最新日期仍如实反映
    assert blog["total_files"] == 2


def test_index_records_zero_for_date_without_data(tmp_path: Path) -> None:
    base = tmp_path / "repo"
    base.mkdir()
    write_source(base, "fixture-a.com", "http://example.invalid/feed.xml")
    daily = exports_dir(base) / "fixture-a.com" / "Daily"
    daily.mkdir(parents=True, exist_ok=True)
    (daily / "summary_2026-06-19.md").write_text(
        "# x\n\n- [a](https://example.invalid/a)\n", encoding="utf-8"
    )
    settings = make_settings(base)
    index.build(settings, "2026-01-01")
    document = json.loads((exports_dir(base) / "index.json").read_text(encoding="utf-8"))
    assert document["metadata"]["total_entries_on_date"] == 0
    assert document["metadata"]["sources_with_data_on_date"] == 0
    assert document["blogs"]["fixture-a.com"]["has_data_on_date"] is False


def test_index_refuses_to_clobber_with_empty_data(tmp_path: Path) -> None:
    """保护性约束：仓库内没有任何 summary 时不得写 index.json。"""
    base = tmp_path / "repo"
    base.mkdir()
    write_source(base, "fixture-a.com", "http://example.invalid/feed.xml")
    settings = make_settings(base)
    result = index.build(settings, "2026-01-01")
    assert result is None
    # 不依赖布局：整棵树里都不允许出现 index.json
    assert sorted(path.name for path in base.rglob("index.json")) == []


def test_deterministic_generated_at_is_fixed(mini_repo: Path) -> None:
    settings = make_settings(mini_repo, BLOG_FEEDS_DETERMINISTIC="1")
    assert index.generated_at_for(settings, "2026-01-01") == "2026-01-01T00:00:00+08:00"
    clockside = make_settings(mini_repo)
    assert index.generated_at_for(clockside, "2026-01-01") != "2026-01-01T00:00:00+08:00"


def test_render_summary_marks_empty_feed(mini_repo: Path) -> None:
    text = storage.render_summary("fixture-empty.com", "2026-01-01", [])
    assert "*No new entries found.*" in text
