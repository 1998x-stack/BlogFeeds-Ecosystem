"""``combined_raw_{date}.md`` 生成。

保护性约束
----------
* 只合并**请求日期**当天存在的 ``summary_{date}.md``（修复 D3 的下游影响）。
* 若当天没有任何 summary，**不写文件**并记 WARNING：避免用空内容覆盖历史产物
  （旧实现会无条件覆盖，属于数据破坏风险）。
* 原子写入，中断不会留下半截文件。
"""

from __future__ import annotations

from pathlib import Path
from typing import List

from ..acquisition.registry import SKIP_DIRS
from ..domain.config import Settings
from ..runtime.logging import get_logger
from . import storage

logger = get_logger("combined")


def collect_summaries(exports_dir: Path, run_date: str) -> List[Path]:
    """返回 ``{exports}/{blog}/Daily/summary_{date}.md`` 的排序列表。

    扫描根必须是 :attr:`Settings.exports_dir`，与 ``summary_path`` 的落点一致；
    否则写进去的 summary 永远合并不到 combined（仓库根已持有历史数据）。
    """
    base = Path(exports_dir)
    found: List[Path] = []
    try:
        entries = sorted(base.iterdir())
    except OSError:
        return found
    for path in entries:
        if not path.is_dir() or path.name.startswith(".") or path.name in SKIP_DIRS:
            continue
        summary = path / "Daily" / ("summary_%s.md" % run_date)
        if summary.is_file():
            found.append(summary)
    return found


def build(settings: Settings, run_date: str) -> int:
    """生成 ``combined_raw_{date}.md``，返回合并的信源数量。"""
    summaries = collect_summaries(settings.exports_dir, run_date)
    if not summaries:
        logger.warning("combined.skipped", extra={"date": run_date, "reason": "no_summaries"})
        print("combined_raw_%s.md skipped: 没有当天的 summary" % run_date)
        return 0

    chunks = [
        "# Combined Raw Feed Summary - %s\n\n" % run_date,
        "*Aggregated from %d source feeds on %s*\n\n" % (len(summaries), run_date),
        "---\n\n",
    ]
    for summary in summaries:
        try:
            chunks.append(summary.read_text(encoding="utf-8"))
        except OSError as exc:  # pragma: no cover - 读取失败降级为跳过
            logger.warning("combined.read_failed", extra={"path": str(summary), "error": str(exc)})
            continue
        chunks.append("\n---\n\n")

    storage.atomic_write_text(settings.combined_path(run_date), "".join(chunks))
    print("combined_raw_%s.md generated (%d sources)" % (run_date, len(summaries)))
    logger.info("combined.written", extra={"date": run_date, "sources": len(summaries)})
    return len(summaries)
