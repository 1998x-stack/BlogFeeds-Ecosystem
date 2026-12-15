"""提取流水线接入（P2-B Task 7）：选版本 -> 提取 -> 回填。

三个入口，一个内核
------------------
``extract_pending``  选 ``extraction_status='not_attempted'`` 的版本（可限条数）；
``extract_article``  显式点名一篇文章的**当前**版本（已终态也重来）；
``extract_ingested`` 只提取本轮（``run_id``）观察到的版本（``fetch --extract`` 用）。

三者共用 :func:`_extract_rows`：取投影行 -> 组装 :class:`ExtractionRequest` -> 交给
:class:`ArticleExtractor` -> 用 :meth:`Repository.apply_extraction` 回填。

续跑（这是 ``--pending`` 唯一的进度存储）
-----------------------------------------
没有"批次表"、没有游标：被处理过的版本写成终态（``succeeded`` / ``partial`` / ``failed`` /
``skipped``）后就不在 ``not_attempted`` 集合里了，所以**同样的 ``limit`` 第二次调用拿到的是
下一批**。进程在中途被打断时，未处理的版本原样留在 ``not_attempted``，下次启动接着来。

并发与隔离
----------
引擎内部按批串行（同站限流友好，见 :mod:`blogfeeds.processing.extract` 的 docstring），
因此并发由本层控制：每条版本一个任务，``asyncio.Semaphore`` 保证**同时在飞的请求 ≤
``concurrency``**（默认 :data:`DEFAULT_EXTRACTION_CONCURRENCY`）。

* **单条失败不中断整批**：提取或回填抛任何 ``Exception`` 都只影响那一条（计入 ``errors``，
  版本保持 ``not_attempted`` 等下一轮），其余照常。
* **取消则整批停**：外层 ``asyncio.CancelledError`` 必须向上传播（否则 ``Ctrl-C`` 停不下来），
  已经回填的版本保留结果，没轮到的仍是 ``not_attempted`` —— 即"取消 = 天然可续跑"。

写库与并发的关系：``Repository.apply_extraction`` 的事务内**不含任何 await**，所以即使在同一个
事件循环里并发跑多条，SQLite 写也是逐条串行完成的（不存在"两个协程交错写同一事务"）。
附带后果：``extraction_attempts.attempt_id`` 的先后是**完成顺序**，不一定与 ``version_id`` 同序——
它是"实际发生了什么"的日志，不要拿它推断批次顺序（批次顺序看 ``version_id``）。
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Any, Dict, Optional, Sequence

from ..acquisition.async_http import AsyncHttpClient
from ..domain.config import Settings
from ..domain.url_policy import UrlPolicy
from ..processing.extract import ArticleExtractor, ExtractionRequest, ExtractionResult
from ..runtime.logging import get_logger
from ..storage.repository import Repository

logger = get_logger("knowledge")

#: 默认并发（同时在飞的提取条数）。取值与采集阶段的 ``max_concurrency`` 同量级：
#: 再高只会把同一个站点的限流与失败分类互相干扰，再低则退化成串行。
DEFAULT_EXTRACTION_CONCURRENCY = 4


@dataclass
class ExtractionBatchReport:
    """一次提取批次的结论。

    计数按**本次结论**统计（不是库里的最终值）：命中不降级规则时 ``by_quality`` 仍记本次的等级，
    库里保留更高级的那份，差量由 ``kept`` 说明。

    Attributes:
        by_status: 结果状态 -> 条数（``succeeded`` / ``partial`` / ``failed`` / ``skipped``）。
        by_quality: 内容等级 -> 条数（``L0_TITLE_ONLY`` … ``L3_FULL_CONTENT``）。
        kept: 因"绝不降级"只记 attempt、没覆盖正文的条数（已包含在 ``by_*`` 里）。
        errors: 抛异常被隔离掉的条数（**不**计入 ``by_*``；这些版本仍是 ``not_attempted``）。
    """

    by_status: Dict[str, int] = field(default_factory=dict)
    by_quality: Dict[str, int] = field(default_factory=dict)
    kept: int = 0
    errors: int = 0

    @property
    def processed(self) -> int:
        """本当处理了多少条（``by_status`` 之和，不含被隔离的失败）。"""
        return sum(self.by_status.values())

    def as_dict(self) -> Dict[str, Any]:
        """稳定序列化形状（``extract --json`` 的契约，键序固定、无嵌套可变对象）。"""
        return {
            "processed": self.processed,
            "by_status": dict(sorted(self.by_status.items())),
            "by_quality": dict(sorted(self.by_quality.items())),
            "kept": self.kept,
            "errors": self.errors,
        }


async def extract_pending(
    repository: Repository,
    settings: Settings,
    *,
    policy: Optional[UrlPolicy] = None,
    limit: Optional[int] = None,
    concurrency: int = DEFAULT_EXTRACTION_CONCURRENCY,
) -> ExtractionBatchReport:
    """提取尚未提取过的版本（``--pending`` 的实现）。

    Args:
        repository: 数据仓储。
        settings: 全局配置（超时/UA 归 ``AsyncHttpClient``）。
        policy: URL 安全策略；``None`` 用完整生产策略（默认拒绝私有/回环地址）。
        limit: 本批最多处理几条；``None`` 表示不设上限。
        concurrency: 同时在飞的提取条数上限。

    Returns:
        :class:`ExtractionBatchReport`；没有待处理版本时各项为空/0（空批次是**成功**，不是错误）。
    """
    rows = repository.pending_extraction_versions(limit)
    return await _extract_rows(repository, settings, rows, policy=policy, concurrency=concurrency)


async def extract_article(
    repository: Repository,
    settings: Settings,
    article_id: int,
    *,
    policy: Optional[UrlPolicy] = None,
    concurrency: int = DEFAULT_EXTRACTION_CONCURRENCY,
) -> Optional[ExtractionBatchReport]:
    """提取一篇文章的当前版本（``--article`` 的实现：显式重试，已终态也重来）。

    Args:
        repository: 数据仓储。
        settings: 全局配置。
        article_id: 文章 id。
        policy: URL 安全策略；``None`` 用完整生产策略。
        concurrency: 并发上限（单条时无意义，保留是为了三个入口同一个签名）。

    Returns:
        报告；**文章不存在**（或没有当前版本）时返回 ``None`` —— 由调用方决定这是"用法错误"
        还是"没什么可做"，本层不把它当成提取失败。
    """
    row = repository.current_version_for_extraction(article_id)
    if row is None:
        return None
    return await _extract_rows(repository, settings, [row], policy=policy, concurrency=concurrency)


async def extract_ingested(
    repository: Repository,
    settings: Settings,
    run_id: str,
    *,
    policy: Optional[UrlPolicy] = None,
    concurrency: int = DEFAULT_EXTRACTION_CONCURRENCY,
) -> ExtractionBatchReport:
    """只提取本轮（``run_id``）观察到的版本（``fetch --extract`` 的实现）。

    刻意**不**退化成 ``extract_pending``：一轮采集不该顺手把历史积压全部抓一遍（那是
    ``extract --pending`` 的职责，由人决定节奏）。这里只碰"刚刚入库的那些版本"。

    Args:
        repository: 数据仓储。
        settings: 全局配置。
        run_id: 本轮运行 id。
        policy: URL 安全策略；``None`` 用完整生产策略。
        concurrency: 并发上限。

    Returns:
        :class:`ExtractionBatchReport`；该轮没有新版本时各项为空/0。
    """
    rows = repository.observed_versions_for_extraction(run_id)
    return await _extract_rows(repository, settings, rows, policy=policy, concurrency=concurrency)


async def _extract_rows(
    repository: Repository,
    settings: Settings,
    rows: Sequence[Dict[str, Any]],
    *,
    policy: Optional[UrlPolicy],
    concurrency: int,
) -> ExtractionBatchReport:
    """内核：把版本投影行跑成提取结果并回填（三条入口唯一的执行路径）。"""
    report = ExtractionBatchReport()
    if not rows:
        logger.info("extract.batch_empty")
        return report
    if concurrency < 1:
        raise ValueError("concurrency 必须 >= 1，收到 %r" % (concurrency,))

    async with AsyncHttpClient(settings, policy or UrlPolicy()) as client:
        extractor = ArticleExtractor(client)
        semaphore = asyncio.Semaphore(concurrency)

        async def process(row: Dict[str, Any]) -> None:
            async with semaphore:
                await _extract_row(repository, extractor, row, report)

        # gather 会把外层取消传给所有子任务（见模块 docstring：取消 = 天然可续跑）
        await asyncio.gather(*(process(row) for row in rows))

    logger.info(
        "extract.batch_done",
        extra={"report": report.as_dict()},
    )
    return report


async def _extract_row(
    repository: Repository,
    extractor: ArticleExtractor,
    row: Dict[str, Any],
    report: ExtractionBatchReport,
) -> None:
    """提取并回填**一条**版本；任何 ``Exception`` 只影响这一条（隔离边界）。"""
    request = _to_request(row)
    try:
        result = (await extractor.extract([request]))[0]
    except Exception as exc:  # 中文注释：一条脏页面/一个解析器异常不得中断整批
        report.errors += 1
        logger.warning(
            "extract.item_failed",
            extra={
                "version_id": request.version_id,
                "stage": "extract",
                "error": type(exc).__name__,
                "error_message": str(exc)[:200],
            },
        )
        return
    try:
        _apply(repository, row, result, report)
    except Exception as exc:
        # 中文注释：回填失败同样只隔离这一条——事务已回滚，版本仍是 not_attempted，下一轮重试。
        report.errors += 1
        logger.warning(
            "extract.item_failed",
            extra={
                "version_id": request.version_id,
                "stage": "apply",
                "error": type(exc).__name__,
                "error_message": str(exc)[:200],
            },
        )


def _apply(
    repository: Repository,
    row: Dict[str, Any],
    result: ExtractionResult,
    report: ExtractionBatchReport,
) -> None:
    """回填一条结果并累计计数（``version_id`` 用库里的整数，不靠字符串回转）。"""
    version_id = int(row["version_id"])
    assert result.version_id == str(version_id), "提取结果必须与请求一一对应"
    applied = repository.apply_extraction(version_id, result)
    report.by_status[result.status] = report.by_status.get(result.status, 0) + 1
    report.by_quality[result.quality] = report.by_quality.get(result.quality, 0) + 1
    if not applied:
        report.kept += 1


def _to_request(row: Dict[str, Any]) -> ExtractionRequest:
    """版本投影：旧 feed_content 参数是摘要，inline_content 才是显式正文。"""
    return ExtractionRequest(
        article_id=str(row["article_id"]),
        version_id=str(row["version_id"]),
        url=_optional_str(row["url"]),
        feed_content=_optional_str(row["summary"]),
        title=_optional_str(row["title"]),
        inline_content=_optional_str(row["feed_content"]),
    )


def _optional_str(value: Any) -> Optional[str]:
    """数据库列 -> ``Optional[str]``（NULL 保持 ``None``；其它转 ``str``）。"""
    return None if value is None else str(value)
