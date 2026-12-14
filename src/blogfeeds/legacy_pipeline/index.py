"""``index.json`` 生成 —— 仓库元数据索引。

统计口径（修复 D8）
------------------
* 每个信源的 ``entries_on_date`` / ``has_data_on_date`` 只针对**请求日期**，
  不再"取最新一份 summary 当成今天"。
* 顶层 ``run_date`` 明确记录统计口径；``total_entries_on_date`` /
  ``sources_with_data_on_date`` 与它严格对应。
* ``generated_at``：默认取墙钟（``generated_at_source="clock"``）；
  ``deterministic=True`` 时固定为 ``{run_date}T00:00:00+08:00``
  （``generated_at_source="fixed"``），用于字节级回归（D9）。

保护性约束
----------
* 若仓库里没有任何信源数据，**不写文件**，避免把历史索引清空。
* 原子写入。
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

from ..acquisition.registry import SKIP_DIRS
from ..domain.config import (
    BEIJING_TZ,
    DATE_FORMAT,
    Settings,
    has_daily_summaries,
    legacy_scan_dir,
)
from ..runtime.logging import get_logger
from . import storage

logger = get_logger("index")

SCHEMA_VERSION = 1


def _summary_dates(daily_dir: Path) -> List[str]:
    """返回某信源已存在的 summary 日期（升序）。"""
    if not daily_dir.is_dir():
        return []
    dates = []
    for path in daily_dir.iterdir():
        name = path.name
        if not (name.startswith("summary_") and name.endswith(".md")):
            continue
        dates.append(name[len("summary_") : -len(".md")])
    return sorted(dates)


def collect_blogs(exports_dir: Path, run_date: str) -> Dict[str, Dict[str, Any]]:
    """收集全部信源的索引信息（按目录名排序，保证确定性）。

    ``exports_dir`` 由调用方用 :func:`blogfeeds.domain.config.legacy_scan_dir` 解析：
    产物写在 ``data/exports``（里面有 summary 才优先），干净检出里历史 summary 只在
    ``legacy/sources``。空根的判据与 combined 共用
    :func:`blogfeeds.domain.config.has_daily_summaries`：根下一份 summary 都没有就返回
    空表（``build`` 据此不写文件），两个 collector 不会对同一个根给出不同答案。
    """
    base = Path(exports_dir)
    blogs: Dict[str, Dict[str, Any]] = {}
    if not has_daily_summaries(base):
        return blogs
    try:
        entries = sorted(base.iterdir())
    except OSError:
        return blogs

    for path in entries:
        if not path.is_dir() or path.name.startswith(".") or path.name in SKIP_DIRS:
            continue
        daily_dir = path / "Daily"
        dates = _summary_dates(daily_dir)
        on_date = run_date in dates
        entries_on_date = (
            storage.count_summary_entries(daily_dir / ("summary_%s.md" % run_date))
            if on_date
            else 0
        )
        blogs[path.name] = {
            "name": path.name,
            "total_files": len(dates),
            "latest_date": dates[-1] if dates else None,
            "has_data_on_date": on_date,
            "entries_on_date": entries_on_date,
        }
    return blogs


def generated_at_for(settings: Settings, run_date: str, now: Optional[datetime] = None) -> str:
    """计算 ``generated_at``，并返回与 ``generated_at_source`` 一致的值。"""
    if settings.deterministic:
        return "%sT00:00:00+08:00" % run_date
    moment = now or datetime.now(BEIJING_TZ)
    return moment.astimezone(BEIJING_TZ).strftime("%Y-%m-%dT%H:%M:%S+08:00")


def build_document(
    settings: Settings,
    run_date: str,
    now: Optional[datetime] = None,
    scan_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """构造 index.json 的完整文档（纯函数，便于测试）。"""
    blogs = collect_blogs(scan_dir or legacy_scan_dir(settings.base_dir), run_date)
    with_data = sum(1 for info in blogs.values() if info["has_data_on_date"])
    entries_on_date = sum(int(info["entries_on_date"]) for info in blogs.values())
    return {
        "metadata": {
            "schema_version": SCHEMA_VERSION,
            "run_date": run_date,
            "generated_at": generated_at_for(settings, run_date, now),
            "generated_at_source": "fixed" if settings.deterministic else "clock",
            "total_blogs": len(blogs),
            "sources_with_data_on_date": with_data,
            "total_entries_on_date": entries_on_date,
            "description": "BlogFeeds-Ecosystem source index",
        },
        "blogs": blogs,
    }


def build(
    settings: Settings,
    run_date: str,
    now: Optional[datetime] = None,
    scan_dir: Optional[Path] = None,
) -> Optional[Path]:
    """生成并写入 ``index.json``；无任何数据时跳过写入。

    Args:
        scan_dir: 扫描根；``None`` 表示用 :func:`legacy_scan_dir` 现算。
            同一轮里要建多个产物时由调用方**算一次**传进来（见 ``core.build_raw_only``）。

    Returns:
        写入的路径；跳过时返回 ``None``。
    """
    document = build_document(settings, run_date, now=now, scan_dir=scan_dir)
    blogs = document["blogs"]
    if not blogs:
        # collect_blogs 已用 config.has_daily_summaries 挡掉"根下没有 summary"的根，因此
        # 走到这里只剩一种原因，与旧的两条提示合并成一条（原 "没有任何信源目录" 是它的特例）。
        logger.warning("index.skipped", extra={"reason": "no_summary_files"})
        print("index.json skipped: 仓库内没有历史 summary，拒绝用空数据覆盖")
        return None

    text = json.dumps(document, indent=2, ensure_ascii=False) + "\n"
    path = storage.atomic_write_text(settings.index_path, text)
    meta = document["metadata"]
    print(
        "index.json updated: %d blogs, %d entries on %s"
        % (meta["total_blogs"], meta["total_entries_on_date"], run_date)
    )
    logger.info(
        "index.written",
        extra={
            "date": run_date,
            "blogs": meta["total_blogs"],
            "entries_on_date": meta["total_entries_on_date"],
        },
    )
    return path


__all__ = [
    "DATE_FORMAT",
    "SCHEMA_VERSION",
    "build",
    "build_document",
    "collect_blogs",
    "generated_at_for",
]
