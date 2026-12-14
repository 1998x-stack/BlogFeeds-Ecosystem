"""异步 RSS/Atom 采集引擎（P1-B）。

结构
----
```text
AcquisitionService
    ├── SourceRegistry      （config/sources.yaml）
    ├── AcquisitionPolicy   （并发/超时/重试/大小上限）
    ├── AsyncHttpClient     （单 session、逐跳 URL 策略、条件请求）
    ├── feedparse           （唯一合法性判定）
    ├── normalize           （ArticleCandidate）
    └── StateStore          （ETag/Last-Modified/失败计数）
```

并发模型
--------
* 全局信号量 ``max_concurrency`` + **每主机**信号量 ``per_host_concurrency``，
  避免对同一站点并发过高。
* 整体时间预算 ``run_timeout_seconds``：超时后取消未完成任务，标记 ``CANCELLED``。
* 不使用无界 ``asyncio.gather``；`asyncio.wait(timeout=...)` 控制预算，
  被取消的任务**逐个 await**，确保信号量与 session 都被正确释放。

确定性
------
* 结果顺序 == 输入信源顺序（与完成先后无关）。
* 重试抖动使用可注入的 ``random.Random(seed)``。
* 时间来源可注入（``clock``），测试可完全确定。
"""

from __future__ import annotations

import asyncio
import hashlib
import random
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple
from urllib.parse import urlsplit

import yaml

from ..domain.config import Settings
from ..domain.errors import ConfigError
from ..domain.models import SUCCESS_STATUSES, FetchResult, FetchStatus
from ..domain.sources import FeedSource, SourceRegistry
from ..domain.url_policy import UrlPolicy
from ..runtime.logging import get_logger
from . import feedparse
from .async_http import AsyncHttpClient, HttpResponse
from .retry import RetryPolicy
from .state import SourceState, StateStore, utcnow

logger = get_logger("acquisition")

#: 默认采集策略（与需求 7.2 的初始设计值一致，需经基准校准）
DEFAULT_POLICY_PATH = Path("config") / "acquisition.yaml"


@dataclass(frozen=True)
class AcquisitionPolicy:
    """采集策略参数。

    Attributes:
        max_concurrency: 全局并发上限。
        per_host_concurrency: 同一主机并发上限。
        connect_timeout_seconds: 连接超时（当前由 aiohttp 总超时覆盖，保留用于配置对齐）。
        request_timeout_seconds: 单请求超时。
        max_attempts: 单信源最大尝试次数（含首次）。
        max_redirects: 最大重定向跳数。
        run_timeout_seconds: 整轮采集时间预算。
        max_feed_bytes: 单响应体上限（解压后）。
        max_entries_per_feed: 单个 Feed **入库**时最多保留多少条条目。
            与 ``Settings.max_entries_per_summary`` 是两件事：后者限制 Markdown 摘要里
            列几条，前者是知识入库的容量护栏，绝不能复用展示口径（P1 复审缺陷 I2：
            复用 10 会让第 11 条之后的文章永远进不了库）。
        backoff_base_seconds / backoff_max_seconds / backoff_jitter_ratio: 退避参数。
        retry_seed: 抖动随机种子（确定性测试用；None 表示真随机）。
    """

    max_concurrency: int = 8
    per_host_concurrency: int = 2
    connect_timeout_seconds: float = 5.0
    request_timeout_seconds: float = 15.0
    max_attempts: int = 3
    max_redirects: int = 5
    run_timeout_seconds: float = 180.0
    max_feed_bytes: int = 5 * 1024 * 1024
    # 入库条目上限取 1000：真实 Feed 全量条目通常在 10~50 条（全量存档站点也只到几百条），
    # 1000 条足以覆盖任何正常 Feed 的历史全量；同时它仍是护栏——5 MiB 响应体可以塞进
    # 十几万条微型条目，feedparser 解析后再逐条转成 FeedEntry 会成倍放大内存占用。
    max_entries_per_feed: int = 1000
    backoff_base_seconds: float = 0.5
    backoff_max_seconds: float = 30.0
    backoff_jitter_ratio: float = 0.3
    retry_seed: Optional[int] = None

    def __post_init__(self) -> None:
        if self.max_concurrency < 1:
            raise ValueError("max_concurrency 必须 ≥ 1")
        if self.per_host_concurrency < 1:
            raise ValueError("per_host_concurrency 必须 ≥ 1")
        if self.max_attempts < 1:
            raise ValueError("max_attempts 必须 ≥ 1")
        if self.request_timeout_seconds <= 0 or self.run_timeout_seconds <= 0:
            raise ValueError("超时必须 > 0")
        if self.max_feed_bytes < 1024:
            raise ValueError("max_feed_bytes 过小（< 1KB）")
        if self.max_entries_per_feed < 1:
            raise ValueError("max_entries_per_feed 必须 ≥ 1")

    @property
    def retry_policy(self) -> RetryPolicy:
        return RetryPolicy(
            max_attempts=self.max_attempts,
            base_delay_seconds=self.backoff_base_seconds,
            max_delay_seconds=self.backoff_max_seconds,
            jitter_ratio=self.backoff_jitter_ratio,
        )

    @classmethod
    def from_mapping(cls, raw: object) -> AcquisitionPolicy:
        """从 YAML 映射构造（未知键 -> 明确错误，避免拼写错误被忽略）。"""
        if raw is None:
            return cls()
        if not isinstance(raw, dict):
            raise ConfigError("采集配置顶层必须是映射")
        section = raw.get("acquisition", raw)
        if not isinstance(section, dict):
            raise ConfigError("acquisition 段必须是映射")
        allowed = set(cls.__dataclass_fields__)
        unknown = sorted(set(section) - allowed)
        if unknown:
            raise ConfigError("采集配置存在未知字段: %s（可用: %s）" % (unknown, sorted(allowed)))
        try:
            return cls(**section)
        except (TypeError, ValueError) as exc:
            raise ConfigError("采集配置非法: %s" % exc) from exc

    @classmethod
    def load(cls, path: Optional[Path] = None) -> AcquisitionPolicy:
        """从文件加载；文件缺失时使用默认值。"""
        if path is None or not Path(path).is_file():
            return cls()
        try:
            raw = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
        except (OSError, yaml.YAMLError) as exc:
            raise ConfigError("采集配置解析失败 %s: %s" % (path, exc)) from exc
        return cls.from_mapping(raw)


@dataclass
class AcquisitionReport:
    """一次采集运行的汇总（所有数值都来自真实执行）。"""

    run_id: str
    started_at: datetime
    finished_at: Optional[datetime] = None
    configured_sources: int = 0
    enabled_sources: int = 0
    attempted_sources: int = 0
    successful_sources: int = 0
    not_modified_sources: int = 0
    empty_sources: int = 0
    failed_sources: int = 0
    cancelled_sources: int = 0
    new_articles: int = 0
    updated_articles: int = 0
    source_results: List[FetchResult] = field(default_factory=list)
    failure_categories: Dict[str, int] = field(default_factory=dict)
    peak_concurrency: int = 0

    @property
    def duration_seconds(self) -> float:
        if self.finished_at is None:
            return 0.0
        return round((self.finished_at - self.started_at).total_seconds(), 3)

    def as_dict(self) -> Dict[str, object]:
        return {
            "run_id": self.run_id,
            "started_at": self.started_at.isoformat(),
            "finished_at": self.finished_at.isoformat() if self.finished_at else None,
            "duration_seconds": self.duration_seconds,
            "configured_sources": self.configured_sources,
            "enabled_sources": self.enabled_sources,
            "attempted_sources": self.attempted_sources,
            "successful_sources": self.successful_sources,
            "not_modified_sources": self.not_modified_sources,
            "empty_sources": self.empty_sources,
            "failed_sources": self.failed_sources,
            "cancelled_sources": self.cancelled_sources,
            "new_articles": self.new_articles,
            "updated_articles": self.updated_articles,
            "failure_categories": dict(sorted(self.failure_categories.items())),
            "peak_concurrency": self.peak_concurrency,
            "source_results": [_result_row(r) for r in self.source_results],
        }


def _result_row(result: FetchResult) -> Dict[str, object]:
    return {
        "source_id": result.source_id,
        "status": result.status.value,
        "requested_url": result.requested_url,
        "final_url": result.final_url,
        "http_status": result.http_status,
        "content_hash": result.content_hash,
        "content_type": result.content_type,
        "elapsed_ms": result.elapsed_ms,
        "attempt_count": result.attempt_count,
        "entries": len(result.entries),
        "error_code": result.error_code,
        "error_message": result.error_message,
    }


class _ConcurrencyGate:
    """全局 + 每主机并发控制，并记录峰值并发（用于基准）。"""

    def __init__(self, max_concurrency: int, per_host: int) -> None:
        self._global = asyncio.Semaphore(max_concurrency)
        self._per_host_limit = per_host
        self._host_semaphores: Dict[str, asyncio.Semaphore] = {}
        self._active = 0
        self.peak = 0

    def _host_sem(self, host: str) -> asyncio.Semaphore:
        sem = self._host_semaphores.get(host)
        if sem is None:
            sem = asyncio.Semaphore(self._per_host_limit)
            self._host_semaphores[host] = sem
        return sem

    class _Ctx:
        def __init__(self, gate: _ConcurrencyGate, host: str) -> None:
            self.gate = gate
            self.host = host

        async def __aenter__(self) -> None:
            await self.gate._global.acquire()
            await self.gate._host_sem(self.host).acquire()
            self.gate._active += 1
            self.gate.peak = max(self.gate.peak, self.gate._active)

        async def __aexit__(self, *exc: object) -> None:
            self.gate._active -= 1
            self.gate._host_sem(self.host).release()
            self.gate._global.release()

    def slot(self, host: str) -> _ConcurrencyGate._Ctx:
        return _ConcurrencyGate._Ctx(self, host)


class AcquisitionService:
    """把"抓取 92 个信源"做成可测试、有界、可解释的服务。

    Args:
        settings: 全局配置。
        registry: 信源注册表。
        policy: 采集策略。
        url_policy: URL 安全策略（测试可传 allow_private_networks=True）。
        state_store: 条件请求状态存储。
        clock: 时间来源（测试可注入）。
        rng: 抖动随机源（测试可注入固定种子）。
        raw_sink: 成功解析到的原始响应回调（内容寻址存储）。
        defer_state_commit: True 表示 ETag/Last-Modified 等内容入库后才提交。
        attempt_sink: 每**次尝试**结束后的回调（重试的每一次都回调）。
        result_sink: 每个**源**的最终结果回调（该源结束即回调，不等到全轮结束）。
    """

    def __init__(  # noqa: PLR0917 - 依赖注入点较多，关键字调用为主
        self,
        settings: Settings,
        registry: SourceRegistry,
        policy: Optional[AcquisitionPolicy] = None,
        url_policy: Optional[UrlPolicy] = None,
        state_store: Optional[StateStore] = None,
        clock: Callable[[], datetime] = utcnow,
        rng: Optional[random.Random] = None,
        raw_sink: Optional[Callable[[bytes], Optional[str]]] = None,
        defer_state_commit: bool = False,
        attempt_sink: Optional[Callable[[FetchResult], None]] = None,
        result_sink: Optional[Callable[[FetchResult], None]] = None,
    ) -> None:
        self.settings = settings
        self.registry = registry
        self.policy = policy or AcquisitionPolicy()
        self.url_policy = url_policy or UrlPolicy()
        from .state import InMemoryStateStore

        self.state_store = state_store or InMemoryStateStore()
        self.clock = clock
        self.rng = rng or random.Random(self.policy.retry_seed)
        #: 成功解析的原始响应回调（供持久层做内容寻址存储）；用完即丢，不缓存整轮。
        #: 接收响应 body，返回**实际存下的**内容哈希；返回 ``None`` 表示没存
        #: （调用方此时必须写 NULL，不得引用任何哈希）。
        self._raw_sink = raw_sink
        #: True 表示条件请求状态**不**在抓取时写入，而是等调用方确认内容已持久化后
        #: 调 :meth:`commit_state` 才写（见 :class:`IngestionRunner`）。
        self._defer_state_commit = defer_state_commit
        self._pending_states: Dict[str, SourceState] = {}
        #: 每**次尝试**结束即回调（重试的每一次都要落到 ``fetch_attempts``，而不是只记最后一次）。
        #: 回调是同步的——持久层在这里的写入不会被采集的并发掩盖。
        self._attempt_sink = attempt_sink
        #: 每个**源**的最终结果回调（成功/失败/取消都调一次，且在**该源结束时**立刻调）。
        self._result_sink = result_sink

    async def run(
        self,
        sources: Optional[Sequence[FeedSource]] = None,
        run_id: Optional[str] = None,
    ) -> AcquisitionReport:
        """执行一轮采集。

        Args:
            sources: 指定信源子集；None 表示全部启用的信源。
            run_id: 运行标识；None 时自动生成。调用方需要"先建 run 行再抓取"时必须显式传入
                ——这是 :class:`IngestionRunner` 修复 BF-RUN-001 的入口。

        Returns:
            :class:`AcquisitionReport`。**永不因单个信源失败而抛异常**；
            只有配置/编程错误才会抛出。
        """
        selected = tuple(sources) if sources is not None else self.registry.enabled()
        report = AcquisitionReport(
            run_id=run_id or new_run_id(),
            started_at=self.clock(),
            configured_sources=len(self.registry.all()),
            enabled_sources=len(self.registry.enabled()),
        )
        logger.info(
            "run.start",
            extra={
                "run_id": report.run_id,
                "sources": len(selected),
                "budget_s": self.policy.run_timeout_seconds,
            },
        )

        if not selected:
            # 空选集必须短路：`asyncio.wait(())` 会抛 `ValueError: Set of Tasks/Futures is empty`。
            # 这条路径真实可达——`fetch --retry-failed` 在健康库上选不到源、
            # `--limit 0` 也会落到这里，不该是崩溃。
            self._summarize(report)
            report.finished_at = self.clock()
            logger.info("run.empty_selection", extra={"run_id": report.run_id})
            return report

        gate = _ConcurrencyGate(self.policy.max_concurrency, self.policy.per_host_concurrency)
        deadline = time.monotonic() + self.policy.run_timeout_seconds

        async with AsyncHttpClient(
            self.settings,
            policy=self.url_policy,
            max_bytes=self.policy.max_feed_bytes,
            max_redirects=self.policy.max_redirects,
            timeout_seconds=self.policy.request_timeout_seconds,
        ) as client:
            tasks: Dict[asyncio.Task[FetchResult], int] = {}
            for index, source in enumerate(selected):
                tasks[
                    asyncio.create_task(self._fetch_and_report(source, client, gate, deadline))
                ] = index
            done, pending = await asyncio.wait(
                tasks.keys(), timeout=self.policy.run_timeout_seconds
            )
            for task in pending:
                task.cancel()
            if pending:
                await asyncio.gather(*pending, return_exceptions=True)
                logger.warning("run.budget_exhausted", extra={"cancelled": len(pending)})

            results: List[Tuple[int, FetchResult]] = []
            for task, index in tasks.items():
                source = selected[index]
                if task in done and not task.cancelled():
                    # 采集任务自己抛出的意外异常只属于这个信源：记为失败继续，
                    # 绝不能让它冒到 `run()` 外面（那会让其它信源的结果一起丢掉）。
                    # `task.exception()` 同时消费掉异常，避免
                    # “Task exception was never retrieved” 警告（本项目把 warning 当错误）。
                    error = task.exception()
                    if error is not None:
                        logger.error(
                            "run.source_crashed",
                            extra={
                                "source": source.source_id,
                                "error": type(error).__name__,
                                "error_message": str(error)[:200],
                            },
                        )
                        results.append((index, _internal_error(source, error)))
                    else:
                        results.append((index, task.result()))
                else:
                    results.append((index, _cancelled(source, 0, "run_budget_exhausted")))

        # 结果顺序 == 输入顺序（确定性）
        report.source_results = [result for _, result in sorted(results, key=lambda r: r[0])]
        self._summarize(report)
        report.finished_at = self.clock()
        report.peak_concurrency = gate.peak
        logger.info(
            "run.done",
            extra={
                "run_id": report.run_id,
                "ok": report.successful_sources,
                "empty": report.empty_sources,
                "failed": report.failed_sources,
                "duration_s": report.duration_seconds,
            },
        )
        return report

    # ── 单信源 ────────────────────────────────────────────────
    async def _fetch_and_report(
        self,
        source: FeedSource,
        client: AsyncHttpClient,
        gate: _ConcurrencyGate,
        deadline: float,
    ) -> FetchResult:
        """抓一个源，并在**它结束时**（而不是全轮结束时）回调 ``result_sink``。

        回调放在这里而不是 ``run()`` 汇总之后：真实规模下 92 个源要抓 77 秒，仅当个别源
        先完成时，持久层就应该能看到"这个源已经收尾"，而不是整轮结束后一次性回写。
        """
        result = await self._fetch_one(source, client, gate, deadline)
        if self._result_sink is not None:
            self._result_sink(result)
        return result

    async def _fetch_one(
        self,
        source: FeedSource,
        client: AsyncHttpClient,
        gate: _ConcurrencyGate,
        deadline: float,
    ) -> FetchResult:
        state = self.state_store.get(source.source_id)
        retry = self.policy.retry_policy
        last: Optional[FetchResult] = None

        for attempt in range(1, retry.max_attempts + 1):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return _cancelled(source, attempt, "run_budget_exhausted")

            response, elapsed_ms = await self._http_get(client, source, state, gate)
            result = self._classify(source, response, elapsed_ms, attempt)
            if self._attempt_sink is not None:
                # 每一次尝试（含将要重试的失败）都先落库，再决定要不要重试
                self._attempt_sink(result)
            self._record_state(source, result, response)
            if result.is_success or result.status is FetchStatus.CANCELLED:
                return result
            last = result

            if (
                not retry.should_retry(result.status, result.http_status)
                or attempt >= retry.max_attempts
            ):
                return result
            delay = retry.delay_for(attempt, response.retry_after_seconds, self.rng)
            if delay > deadline - time.monotonic():
                # 剩余预算不够退避：立即返回当前失败，不空转
                return last
            logger.debug(
                "fetch.retry",
                extra={"source": source.source_id, "attempt": attempt, "delay_s": round(delay, 3)},
            )
            await asyncio.sleep(delay)

        return last or _cancelled(source, retry.max_attempts, "unknown")

    async def _http_get(
        self,
        client: AsyncHttpClient,
        source: FeedSource,
        state: SourceState,
        gate: _ConcurrencyGate,
    ) -> Tuple[HttpResponse, int]:
        """带并发闸门的 GET（全局 + 每主机）。

        Returns:
            ``(response, elapsed_ms)``。``elapsed_ms`` **只统计实际请求耗时**，
            不包含在信号量上排队等待的时间——否则并发压测的延迟会被排队时间污染。
        """
        host = (urlsplit(source.feed_url).hostname or "").lower()
        async with gate.slot(host):
            started = time.monotonic()
            response = await client.get(
                source.feed_url, etag=state.etag, last_modified=state.last_modified
            )
            return response, int((time.monotonic() - started) * 1000)

    def _classify(  # noqa: PLR0911 - 状态分类天然多分支，每个分支都必须显式
        self, source: FeedSource, response: HttpResponse, elapsed_ms: int, attempt: int
    ) -> FetchResult:
        """把 HTTP 响应翻译为 :class:`FetchResult`（唯一判定处）。"""
        common: Dict[str, Any] = {
            "source_id": source.source_id,
            "url": source.feed_url,
            "final_url": response.final_url,
            "http_status": response.status or None,
            "elapsed_ms": elapsed_ms,
            "attempt_count": attempt,
            "content_type": response.content_type or None,
        }

        if response.failure is not None:
            return FetchResult.fail(
                "acquisition",
                response.failure,
                error_code=response.error_code,
                error_message=response.error_message,
                detail=response.error_code or response.failure.value,
                retry_after_seconds=response.retry_after_seconds,
                **common,
            )

        if response.status == 304:
            return FetchResult.fail(
                "acquisition",
                FetchStatus.NOT_MODIFIED,
                detail="http_status=304",
                **common,
            )

        if response.status == 429:
            return FetchResult.fail(
                "acquisition",
                FetchStatus.RATE_LIMITED,
                error_code="rate_limited",
                error_message="HTTP 429",
                detail="http_status=429",
                retry_after_seconds=response.retry_after_seconds,
                **common,
            )

        if not 200 <= response.status < 300:
            return FetchResult.fail(
                "acquisition",
                FetchStatus.HTTP_ERROR,
                error_code="http_%d" % response.status,
                error_message="HTTP %d" % response.status,
                detail="http_status=%d" % response.status,
                **common,
            )

        text = response.body.decode("utf-8", errors="replace")
        content_hash = hashlib.sha256(response.body).hexdigest()
        try:
            status, inspection = feedparse.classify(
                text,
                # 入库要看全部条目：这里必须用采集策略自己的上限，
                # 不能复用展示口径 max_entries_per_summary（默认 10 会静默截断）。
                max_entries=self.policy.max_entries_per_feed,
                strict=self.settings.strict_feed_validation,
            )
        except Exception as exc:  # 解析器自身缺陷（不是外部输入问题）
            logger.warning(
                "fetch.parse_error", extra={"source": source.source_id, "error": str(exc)}
            )
            return FetchResult.fail(
                "acquisition",
                FetchStatus.PARSE_ERROR,
                error_code="parse_error",
                error_message=str(exc)[:200],
                detail="parse_error",
                content_hash=content_hash,
                **common,
            )

        common["content_hash"] = content_hash
        raw_object_hash: Optional[str] = None
        if status.is_success and self._raw_sink is not None:
            try:
                raw_object_hash = self._raw_sink(response.body)
            except Exception as exc:  # 存储失败不应让采集结果变成失败
                logger.warning(
                    "fetch.raw_store_failed",
                    extra={"source": source.source_id, "error": type(exc).__name__},
                )
        if status.is_success:
            return FetchResult.ok(
                text,
                "acquisition",
                status=status,
                inspection=inspection,
                detail=inspection.detail,
                raw_object_hash=raw_object_hash,
                **common,
            )
        return FetchResult.fail(
            "acquisition",
            status,
            error_code=status.value,
            error_message=inspection.detail or status.value,
            detail=inspection.detail or status.value,
            **common,
        )

    def _record_state(
        self, source: FeedSource, result: FetchResult, response: HttpResponse
    ) -> None:
        """更新条件请求状态。

        规则：
          * 只有**成功**（含 ``EMPTY`` / ``NOT_MODIFIED``）才推进验证器与成功时间；
          * ``NOT_MODIFIED`` 只刷新时间，不覆盖验证器；
          * 失败时只累加失败计数，**绝不**写入新的 ETag（否则会永久 304 卡死）。

        ``defer_state_commit=True`` 时这里只是“记下候选状态”：ETag 必须等内容真的
        入库之后才提交（否则中断/崩溃会让下一轮 304，那批条目永远进不了库）。
        """
        now = self.clock()
        previous = self.state_store.get(source.source_id)
        success = result.status in SUCCESS_STATUSES
        etag = response.etag if success and result.status is not FetchStatus.NOT_MODIFIED else None
        last_modified = (
            response.last_modified
            if success and result.status is not FetchStatus.NOT_MODIFIED
            else None
        )
        state = previous.with_check(
            status=result.status.value,
            checked_at=now,
            etag=etag,
            last_modified=last_modified,
            content_hash=result.content_hash,
            success=success,
        )
        if self._defer_state_commit:
            self._pending_states[source.source_id] = state
        else:
            self.state_store.put(state)

    def commit_state(self, source_id: str) -> None:
        """提交该信源的待定状态（调用方在内容/尝试已持久化之后调）。

        未开启 ``defer_state_commit`` 或没有待定状态时是空操作。
        """
        pending = self._pending_states.pop(source_id, None)
        if pending is not None:
            self.state_store.put(pending)

    def _summarize(self, report: AcquisitionReport) -> None:
        report.attempted_sources = len(report.source_results)
        for result in report.source_results:
            status = result.status
            if status is FetchStatus.OK:
                report.successful_sources += 1
            elif status is FetchStatus.EMPTY:
                report.empty_sources += 1
            elif status is FetchStatus.NOT_MODIFIED:
                report.not_modified_sources += 1
            elif status is FetchStatus.CANCELLED:
                report.cancelled_sources += 1
            else:
                report.failed_sources += 1
                key = result.error_code or status.value
                report.failure_categories[key] = report.failure_categories.get(key, 0) + 1


def _cancelled(source: FeedSource, attempt: int, code: str) -> FetchResult:
    return FetchResult.fail(
        "acquisition",
        FetchStatus.CANCELLED,
        source_id=source.source_id,
        url=source.feed_url,
        attempt_count=attempt,
        error_code=code,
        error_message="运行预算耗尽或被取消",
        detail=code,
    )


def _internal_error(source: FeedSource, exc: BaseException) -> FetchResult:
    """把采集任务抛出的意外异常收敛为“这一个信源失败”的结果。

    归类为 ``NETWORK_ERROR``（带 ``error_code=internal_error``）：下次
    ``fetch --retry-failed`` 会再试它们，而不是永久丢弃。
    """
    return FetchResult.fail(
        "acquisition",
        FetchStatus.NETWORK_ERROR,
        source_id=source.source_id,
        url=source.feed_url,
        attempt_count=0,
        error_code="internal_error",
        error_message=("%s: %s" % (type(exc).__name__, exc))[:200],
        detail="internal_error",
    )


def new_run_id() -> str:
    """生成一个运行标识（``<UTC 秒级时间戳>-<8 位随机>``）。

    公开而非私有：BF-RUN-001 之后 run 行必须在**抓取之前**创建，因此生成 id 的人从
    :class:`AcquisitionService` 变成了调用方（:class:`IngestionRunner`）。
    """
    return "%s-%s" % (
        datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ"),
        uuid.uuid4().hex[:8],
    )
