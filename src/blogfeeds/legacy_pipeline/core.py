"""流水线编排：装配链路 -> 逐源抓取 -> 落盘 -> 汇总。

关键不变量
----------
1. **单一 session**：整个运行期间只有一个 ``aiohttp.ClientSession``，
   由 :func:`run_async` 用 ``async with`` 创建并保证关闭（修复 D2）；它的 connector
   带着整轮共享的 :class:`PinnedResolver`，fetcher 每跳把已校验地址钉进去（G36）。
2. **日期贯穿**：``run_date`` 从 CLI 一直传到 summary 文件名、combined 文件名
   与 index.json 统计（修复 D3/D8）。模块内不再存在"导入时求值的 TODAY"。
3. **顺序确定**：信源按目录名排序、逐源串行抓取，保证同一输入得到同一结果（D9）。
"""

from __future__ import annotations

import asyncio
from typing import List, Optional, Sequence

from ..acquisition import registry
from ..acquisition.async_http import build_pinned_session
from ..acquisition.fetcher import BaseFetcher, build_chain
from ..acquisition.pinned_resolver import PinnedResolver
from ..domain.config import Settings, legacy_scan_dir, today_in_beijing
from ..domain.errors import ConfigError
from ..domain.models import (
    OUTCOME_EMPTY,
    OUTCOME_FAILED,
    OUTCOME_OK,
    FetchResult,
    RunReport,
    SourceOutcome,
)
from ..domain.url_policy import UrlPolicy
from ..runtime.logging import get_logger
from . import combined as combined_mod
from . import storage

logger = get_logger("core")


async def run_async(
    settings: Settings,
    fetcher_chain: Optional[Sequence[str]] = None,
    run_date: Optional[str] = None,
    rebuild_index: bool = True,
    url_policy: Optional[UrlPolicy] = None,
) -> RunReport:
    """执行一次完整流水线并返回报告。

    Args:
        settings: 强类型配置。
        fetcher_chain: fetcher 名称序列；``None`` 表示全部已注册的顺序。
        run_date: ``YYYY-MM-DD``；``None`` 表示北京时间当天。
        rebuild_index: 是否重建 index.json。
        url_policy: 目标侧安全策略；``None`` 表示每个 fetcher 用默认的完整生产策略。
            测试向本地 fixture server 抓取时**必须显式**传入放行那个主机的策略——
            默认值故意不随环境变化。

    Raises:
        CliUsageError: 链路名称非法。
        ConfigError: 链路中没有任何可用的 fetcher（通常是配置缺失）。
    """
    date = run_date or today_in_beijing()
    sources = registry.all_sources(settings.base_dir)
    report = RunReport(run_date=date, total=len(sources))

    logger.info(
        "run.start",
        extra={"date": date, "sources": len(sources), "base_dir": str(settings.base_dir)},
    )

    # 单一 session，整个运行期间复用，退出时确保关闭；connector 带着整轮共享的钉住表
    pinned_resolver = PinnedResolver()
    async with build_pinned_session(settings, pinned_resolver) as session:
        chain = build_chain(
            settings,
            session=session,
            names=fetcher_chain,
            url_policy=url_policy,
            pinned_resolver=pinned_resolver,
        )
        if not chain:
            raise ConfigError(
                "没有可用的 fetcher（检查 --chain 参数与可用实现）：%s"
                % ", ".join(fetcher_chain or [])
            )
        for position, source in enumerate(sources, 1):
            outcome = await _process_source(settings, chain, source, date)
            report.add(outcome)
            _emit_progress(position, len(sources), outcome)

    combined_mod.build(settings, date)
    if rebuild_index:
        from . import index as index_mod

        index_mod.build(settings, date)

    logger.info(
        "run.done",
        extra={
            "date": date,
            "ok": len(report.succeeded),
            "empty": len(report.empty),
            "failed": len(report.failed),
            "entries": report.entries_written,
        },
    )
    _emit_summary(report)
    return report


async def _process_source(
    settings: Settings,
    chain: List[BaseFetcher],
    source: registry.BlogSource,
    date: str,
) -> SourceOutcome:
    """抓取单个信源并落盘，返回结果分类。"""
    result = FetchResult.fail("none", detail="no_fetcher")
    tried: List[str] = []
    for fetcher in chain:
        tried.append(fetcher.fetcher_name)
        result = await fetcher.fetch(source.rss_url)
        # 成功有两种：OK（有条目）与 EMPTY（合法空 Feed），链路上都停止重试
        if result.is_success:
            break

    if not result.is_success:
        logger.warning(
            "source.failed",
            extra={
                "folder": source.folder,
                "status": result.status.value,
                "tried": ",".join(tried),
                "detail": result.detail,
            },
        )
        return SourceOutcome(
            folder=source.folder,
            outcome=OUTCOME_FAILED,
            fetcher=result.fetcher,
            detail="%s:%s" % (result.status.value, result.detail or "-"),
        )

    entries = list(result.entries)
    # 即使是空 Feed 也写一份 summary：留下"当天确实检查过"的痕迹，
    # 同时保证 index/combined 的口径可复核。
    path = settings.summary_path(source.folder, date)
    storage.atomic_write_text(path, storage.render_summary(source.folder, date, entries))
    logger.debug(
        "source.saved",
        extra={
            "folder": source.folder,
            "entries": len(entries),
            "status": result.status.value,
            "path": str(path),
        },
    )
    return SourceOutcome(
        folder=source.folder,
        outcome=OUTCOME_OK if entries else OUTCOME_EMPTY,
        entries=len(entries),
        fetcher=result.fetcher,
        detail=result.status.value,
    )


def _emit_progress(position: int, total: int, outcome: SourceOutcome) -> None:
    """人类可读进度行（stdout，便于管道与人工查看）。"""
    if outcome.outcome == OUTCOME_OK:
        label = "OK"
        suffix = "(%d entries via %s)" % (outcome.entries, outcome.fetcher)
    elif outcome.outcome == OUTCOME_EMPTY:
        label = "EMPTY"
        suffix = "(0 entries, valid feed via %s)" % outcome.fetcher
    else:
        label = "FAIL"
        suffix = "(%s)" % outcome.detail
    line = "  [%d/%d] %s ... %s %s" % (position, total, outcome.folder, label, suffix)
    print(line.rstrip())


def _emit_summary(report: RunReport) -> None:
    print(
        "\n=== Done: %d/%d feeds saved (empty: %d) ==="
        % (len(report.succeeded), report.total, len(report.empty))
    )
    if report.failed:
        print("\nFailed (%d):" % len(report.failed))
        for outcome in report.failed:
            print("  - %s (%s)" % (outcome.folder, outcome.detail or "unknown"))


def run(
    fetcher_chain: Optional[Sequence[str]] = None,
    today: Optional[str] = None,
    settings: Optional[Settings] = None,
    rebuild_index: bool = True,
    url_policy: Optional[UrlPolicy] = None,
) -> RunReport:
    """同步入口（供脚本/兼容调用方使用）。

    内部通过 :func:`asyncio.run` 驱动 :func:`run_async`。
    在已有事件循环中调用会抛 ``RuntimeError``——此时请直接用 ``run_async``。
    """
    resolved = settings or Settings.from_env()
    return asyncio.run(
        run_async(
            resolved,
            fetcher_chain=fetcher_chain,
            run_date=today,
            rebuild_index=rebuild_index,
            url_policy=url_policy,
        )
    )


def build_raw_only(settings: Settings, run_date: str) -> int:
    """只重建 combined_raw 与 index.json（不抓取）。

    两个 builder 都可能因"没有可重建的内容"而跳过（保护性约束：不用空数据覆盖历史产物）。
    CLI 需要区分"真的产出了东西"与"什么都没做"，否则脚本/CI 会把空转当成成功，
    所以这里返回**实际写出的产物个数**（0～2），而不是 ``None``。

    扫描根在此**只算一次**，两个 builder 共用同一个值：判据现在是
    :func:`blogfeeds.domain.config.has_daily_summaries`（内容），因此 combined 的写入刚
    建出的空 ``data/exports`` 本身不会再被选中；保留单次解析是为了让两个 builder 在任何
    情况下都不可能拿到不同根。
    """
    from . import index as index_mod

    scan_dir = legacy_scan_dir(settings.base_dir)
    written = int(combined_mod.build(settings, run_date, scan_dir=scan_dir) > 0)
    written += int(index_mod.build(settings, run_date, scan_dir=scan_dir) is not None)
    return written
