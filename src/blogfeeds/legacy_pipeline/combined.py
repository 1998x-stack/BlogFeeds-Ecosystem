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
from typing import List, Optional

from ..acquisition.registry import SKIP_DIRS
from ..domain.config import Settings, has_daily_summaries, legacy_scan_dir
from ..runtime.logging import get_logger
from . import storage

logger = get_logger("combined")


def collect_summaries(exports_dir: Path, run_date: str) -> List[Path]:
    """返回 ``{exports}/{blog}/Daily/summary_{date}.md`` 的排序列表。

    ``exports_dir`` 由调用方用 :func:`blogfeeds.domain.config.legacy_scan_dir` 解析：
    正常运行时是 :attr:`Settings.exports_dir`（产物落点，里面有 summary 才选中），
    干净检出里退回 ``legacy/sources``。扫描根必须与 summary 的落点/归档位置一致，
    否则写进去的 summary 永远合并不到 combined。

    空根的判据与 index 共用 :func:`blogfeeds.domain.config.has_daily_summaries`：
    根下一份 summary 都没有就直接返回空表，不把"空目录"当成"当天没数据"。
    """
    base = Path(exports_dir)
    found: List[Path] = []
    if not has_daily_summaries(base):
        return found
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


def build(settings: Settings, run_date: str, scan_dir: Optional[Path] = None) -> int:
    """生成 ``combined_raw_{date}.md``，返回合并的信源数量。

    Args:
        scan_dir: 扫描根；``None`` 表示用 :func:`legacy_scan_dir` 现算。
            同一轮里要建多个产物时由调用方**算一次**传进来（见 ``core.build_raw_only``）。
    """
    summaries = collect_summaries(scan_dir or legacy_scan_dir(settings.base_dir), run_date)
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
