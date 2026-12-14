"""采集 + 持久化流水线（P1-C / P2-B.0 BF-RUN-001）。

把 :class:`blogfeeds.acquisition.AcquisitionService` 与 SQLite 仓储连起来：

```text
IngestionRunner.run()
  ├─ repository.sync_sources()              信源快照入库
  ├─ repository.recover_stale_runs()        上一轮被 kill -9 的 running 行 -> failed + 证据
  ├─ repository.start_run()                 运行记录（running）——**抓取之前**
  ├─ AcquisitionService.run(run_id=...)
  │    ├─ attempt_sink -> record_attempt()  每一次尝试都落 fetch_attempts（各自事务）
  │    ├─ raw_sink -> raw_objects           原始响应内容寻址落盘
  │    └─ result_sink -> note_run_progress() 每个源收尾即刷新 crawl_runs 进度
  ├─ 逐源：ingest_source()                  文章身份/版本/观察增量入库（一源一事务）
  ├─ 逐源成功才 service.commit_state()      入库提交后才推进 ETag
  └─ repository.finish_run(status=...)      运行终态（completed / cancelled / failed）
```

Run 与 Job 的界线（P2-C 再实现 Job，本任务只留口子）
------------------------------------------------------
* **Run** = 一次进程内的采集执行（``crawl_runs`` 一行）。它可能被中断，中断后由
  :meth:`Repository.recover_stale_runs` 标成 ``failed`` 并留下 ``abandoned`` 证据。
* **Job** = P2-C 的持久预约单元（租约/重试/幂等键）。worker 领到 job 之后**再创建** run。
* 两者**不合并**成一张表；本文件只保证"一次执行怎么记账"，将来 P2-C 若要把 run 关联到 job，
  按迁移规则新增列，不动这里的状态取值（``running`` / ``completed`` / ``cancelled`` / ``failed``）。
"""

from __future__ import annotations

import asyncio
import sqlite3
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, Optional, Sequence

from ..acquisition import normalize
from ..acquisition.service import (
    AcquisitionPolicy,
    AcquisitionReport,
    AcquisitionService,
    new_run_id,
)
from ..acquisition.state import utcnow
from ..domain.config import Settings
from ..domain.errors import StorageError
from ..domain.identity import SKIPPED_NO_IDENTITY
from ..domain.models import FetchResult, FetchStatus
from ..domain.sources import FeedSource, SourceRegistry
from ..domain.url_policy import UrlPolicy
from ..runtime.logging import get_logger
from ..storage.database import DEFAULT_DB_RELPATH, Database
from ..storage.raw_store import DEFAULT_RAW_DIR_RELPATH, RawObjectStore
from ..storage.repository import IngestSummary, Repository
from ..storage.sqlite_state import SqliteStateStore

logger = get_logger("ingest")

#: 陈旧 ``running`` 行的默认阈值（秒）。远大于 ``run_timeout_seconds`` 默认 180s：
#: 判据是"上一轮已经死透了"，不是"这轮跑得有点久"，并发中的长跑不能被误收。
DEFAULT_STALE_AFTER_SECONDS = 3600.0

#: 入库失败分类（**不**进错误消息，只进 ``failure_categories`` 的键名）。
#: 键名形如 ``ingest_failed_<class>``；未登记的类型用 ``exc.__class__.__name__.lower()``。
_FAULT_CLASSES: Dict[type, str] = {
    sqlite3.IntegrityError: "integrity",
    sqlite3.OperationalError: "operational",
    sqlite3.DatabaseError: "database",
    StorageError: "storage",
    OSError: "oserror",
}


def classify_ingest_error(exc: BaseException) -> str:
    """把入库异常归成稳定类别名（用于 ``failure_categories`` 的键后缀）。

    Args:
        exc: 该信源入库时抛出的异常。

    Returns:
        类别名：``integrity`` / ``operational`` / ``database`` / ``storage`` / ``oserror``，
        其余用异常类名的小写形式（如 ``runtimeerror``）。

    先查表再兜底：``sqlite3.IntegrityError`` 是 ``DatabaseError`` 的子类，顺序不能倒。
    """
    for error_type, name in _FAULT_CLASSES.items():
        if isinstance(exc, error_type):
            return name
    return exc.__class__.__name__.lower()


@dataclass
class IngestionResult:
    """一次"采集 + 入库"的完整结果。"""

    report: AcquisitionReport
    ingest: IngestSummary


class IngestionRunner:
    """把采集结果增量写入 SQLite。

    一轮执行的生命周期（顺序即约束，见模块 docstring）：**先建 run 行，再抓取**；
    每次尝试即时落库；每个源一个事务；只有入库提交后才推进 ETag；最后写终态。
    任何一步崩溃都不会出现"库里查不到这一轮"，也不会留下永远不会收尾的 ``running`` 行
    （``recover_stale_runs`` 是那条补救路径）。

    Args:
        settings: 全局配置。
        registry: 信源注册表。
        database: 已迁移的数据库（也可传未迁移的，由 :meth:`ensure_schema` 处理）。
        policy: 采集策略。
        url_policy: URL 安全策略（测试可精确放行 fixture 主机）。
        raw_store: 原始响应存储；None 表示不保存正文。
        clock: 时间来源（测试可注入）。
        stale_after_seconds: 陈旧 ``running`` 行的恢复阈值（秒）；测试注入 ``0``。
    """

    def __init__(  # noqa: PLR0917 - 依赖注入点较多，关键字调用为主
        self,
        settings: Settings,
        registry: SourceRegistry,
        database: Database,
        policy: Optional[AcquisitionPolicy] = None,
        url_policy: Optional[UrlPolicy] = None,
        raw_store: Optional[RawObjectStore] = None,
        clock: Callable[[], datetime] = utcnow,
        stale_after_seconds: float = DEFAULT_STALE_AFTER_SECONDS,
    ) -> None:
        self.settings = settings
        self.registry = registry
        self.policy = policy or AcquisitionPolicy()
        self.url_policy = url_policy or UrlPolicy()
        self.db = database
        self.raw_store = raw_store
        self.repository = Repository(database, raw_store)
        self.state_store = SqliteStateStore(database)
        self.clock = clock
        self.stale_after_seconds = stale_after_seconds

    @classmethod
    def from_settings(
        cls,
        settings: Settings,
        registry: SourceRegistry,
        db_path: Optional[Path] = None,
        raw_dir: Optional[Path] = None,
        **kwargs: object,
    ) -> IngestionRunner:
        """用默认路径构造（``data/`` 下的 SQLite 数据库与 ``data/raw``）。"""
        db = Database(db_path or (settings.base_dir / DEFAULT_DB_RELPATH))
        db.migrate()
        store = RawObjectStore(raw_dir or (settings.base_dir / DEFAULT_RAW_DIR_RELPATH))
        return cls(
            settings=settings,
            registry=registry,
            database=db,
            raw_store=store,
            **kwargs,  # type: ignore[arg-type]
        )

    def ensure_schema(self) -> None:
        self.db.migrate()

    async def run(
        self, sources: Optional[Sequence[FeedSource]] = None, run_id: Optional[str] = None
    ) -> IngestionResult:
        """执行一轮采集并增量入库。

        生命周期（顺序是需求，不是实现细节）：

        1. ``ensure_schema()`` -> ``recover_stale_runs()`` -> ``sync_sources()``；
        2. 生成/接受 ``run_id`` 并 ``start_run(..., status='running')``——**在抓取之前**，
           所以抓取期间（真实规模约 77 秒）库里就查得到这一轮；
        3. 抓取：``attempt_sink`` 把每次尝试写进 ``fetch_attempts``，``result_sink`` 在源
           收尾时刷新 ``crawl_runs`` 进度；
        4. 入库：逐源 ``ingest_source()``（一源一事务），**成功才**提交 ETag；某个源抛异常
           只影响它自己（记 ``ingest_failed`` 尝试行 + ``failure_categories`` 计数，不推进
           ETag，继续下一个源）；既无 ``external_id`` 也无可用 URL 的条目逐条跳过并计入
           ``skipped_no_identity``（不建文章、不用标题判重，同源其余条目照常入库）；
        5. 收尾：``finish_run()``，状态映射 = 有取消 -> ``cancelled``；抓取到的源全部失败
           -> ``failed``；否则 ``completed``。``asyncio.CancelledError`` 也先写 ``cancelled``
           再向上抛（取消不是失败）。

        重复 ``run_id``：续跑（复用那一行，不新建、不清空文章），语义与理由写在
        :meth:`Repository.start_run` 的 docstring 里。``kill -9`` 造成的中断由
        ``recover_stale_runs`` 收尾；"最后一个源入库成功到 ``finish_run`` 之间被打断"这一段
        窗口内，文章已在库、run 会在下一次启动时被标 ``abandoned``（见证据文件的剩余风险）。

        Args:
            sources: 只跑这些信源；None 表示全部启用的信源。
            run_id: 显式运行标识（可复用）；None 时自动生成。

        Returns:
            :class:`IngestionResult`（采集报告 + 入库汇总）。

        Raises:
            asyncio.CancelledError: 调用方取消时先写 ``cancelled`` 终态，再原样抛出。
        """
        self.ensure_schema()
        self._recover_stale_runs()
        self.repository.sync_sources(self.registry.all())

        effective_run_id = run_id or new_run_id()
        started_at = self.clock()
        created = self.repository.start_run(
            effective_run_id,
            started_at,
            configured_sources=len(self.registry.all()),
            enabled_sources=len(self.registry.enabled()),
        )
        if not created:
            logger.warning("ingest.run_resumed", extra={"run_id": effective_run_id})

        progress = _RunProgress(run_id=effective_run_id, repository=self.repository)
        service = AcquisitionService(
            settings=self.settings,
            registry=self.registry,
            policy=self.policy,
            url_policy=self.url_policy,
            state_store=self.state_store,
            raw_sink=self._store_raw,
            # 条件请求状态留到"真的入库成功"之后才提交（见下方 commit_state）
            defer_state_commit=True,
            attempt_sink=self._attempt_recorder(effective_run_id),
            result_sink=progress.note,
        )
        try:
            report = await service.run(sources=sources, run_id=effective_run_id)
            total = self._ingest_report(service, report)
        except asyncio.CancelledError:
            self._finish_cancelled(effective_run_id, started_at)
            raise

        report.new_articles = total.new_articles
        report.updated_articles = total.updated_articles
        # 身份冲突与"无身份跳过"的计数在这里并入 report —— **不要**把这段挪进 finish_run()：
        # finish_run 只负责把现有字典写出去（BF-ID-001 的合并刻意留在这个位置）。
        for kind, count in total.identity_conflicts.items():
            _bump_category(report.failure_categories, "identity_conflict_%s" % kind, count)
        if total.skipped_no_identity:
            _bump_category(
                report.failure_categories, SKIPPED_NO_IDENTITY, total.skipped_no_identity
            )
        status = _run_status(report)
        self.repository.finish_run(report, status=status)
        logger.info(
            "ingest.done",
            extra={
                "run_id": report.run_id,
                "status": status,
                "new": total.new_articles,
                "updated": total.updated_articles,
                "unchanged": total.unchanged_articles,
                "identity_conflicts": dict(sorted(total.identity_conflicts.items())),
                "skipped_no_identity": total.skipped_no_identity,
            },
        )
        return IngestionResult(report=report, ingest=total)

    # ── 内部 ─────────────────────────────────────────────────
    def _ingest_report(
        self, service: AcquisitionService, report: AcquisitionReport
    ) -> IngestSummary:
        """逐源入库（一源一事务）；单个源的失败只记在它自己名下，循环继续。"""
        observed_at = self.clock()
        total = IngestSummary()
        for result in report.source_results:
            if result.status not in (FetchStatus.OK, FetchStatus.EMPTY):
                # 没有内容要入库（失败 / 304 / 取消）：这次尝试本身就是全部后果
                service.commit_state(result.source_id)
                continue
            if result.inspection is None:  # pragma: no cover - 成功必有解析结果
                service.commit_state(result.source_id)
                continue
            try:
                total.merge(
                    self.repository.ingest_source(
                        run_id=report.run_id,
                        source_id=result.source_id,
                        candidates=normalize.to_candidates(
                            result.source_id, result.inspection, observed_at
                        ),
                        # 只能引用真正落盘的原文；--no-raw 时是 None（写 NULL）
                        raw_object_hash=result.raw_object_hash,
                        observed_at=observed_at,
                    )
                )
            except Exception as exc:  # 一个源的失败不得污染整轮
                # 隔离边界：这一源的异常在**它自己的事务**里回滚，其它源继续。
                # 不推进 ETag（commit_state 不调用），下一轮会重新抓取这个源。
                self._record_ingest_failure(report, result, exc)
                continue
            # 入库事务提交后才允许推进 ETag：此刻崩溃也不会让下一轮误 304，
            # 那批条目因此不会永久丢失（旧顺序先写状态、后入库）。
            service.commit_state(result.source_id)
        return total

    def _record_ingest_failure(
        self, report: AcquisitionReport, result: FetchResult, exc: BaseException
    ) -> None:
        """把一个源的入库失败记进三处：尝试行、``failure_categories``、日志。"""
        fault = classify_ingest_error(exc)
        message = "%s: %s" % (type(exc).__name__, exc)
        # 抓取那次尝试已经有一行（fetch_attempts 没有唯一约束，这一行是"入库阶段"新增的）
        self.repository.record_attempt(
            run_id=report.run_id,
            source_id=result.source_id,
            attempt_number=(result.attempt_count or 1) + 1,
            status="ingest_failed",
            error_code="ingest_failed",
            error_message=message,
            content_hash=result.content_hash,
            created_at=self.clock(),
        )
        _bump_category(report.failure_categories, "ingest_failed_%s" % fault, 1)
        _mark_source_failed(report, result)
        logger.error(
            "ingest.source_failed",
            extra={
                "run_id": report.run_id,
                "source_id": result.source_id,
                "fault": fault,
                "error": type(exc).__name__,
                "error_message": str(exc)[:200],
            },
        )

    def _attempt_recorder(self, run_id: str) -> Callable[[FetchResult], None]:
        """构造 ``attempt_sink``：每一次抓取尝试各写一行 ``fetch_attempts``（独立事务）。"""

        def record(result: FetchResult) -> None:
            self.repository.record_attempt(
                run_id=run_id,
                source_id=result.source_id,
                attempt_number=result.attempt_count or 1,
                status=result.status.value,
                http_status=result.http_status,
                error_code=result.error_code,
                error_message=result.error_message,
                elapsed_ms=result.elapsed_ms,
                content_hash=result.content_hash,
                created_at=self.clock(),
            )

        return record

    def _recover_stale_runs(self) -> None:
        """启动时收掉上一轮被 kill -9 留下的 ``running`` 行（幂等，永不碰已收尾的行）。"""
        recovered = self.repository.recover_stale_runs(
            now=self.clock(), stale_after_seconds=self.stale_after_seconds
        )
        if recovered:
            logger.warning(
                "ingest.runs_recovered",
                extra={
                    "count": len(recovered),
                    "run_ids": [item["run_id"] for item in recovered],
                    "reason": "stale_running_on_startup",
                },
            )

    def _finish_cancelled(self, run_id: str, started_at: datetime) -> None:
        """写 ``cancelled`` 终态；报告还没生成时用一份空报告（计数保持 0，不编造结果）。"""
        report = AcquisitionReport(run_id=run_id, started_at=started_at, finished_at=self.clock())
        self.repository.finish_run(report, status="cancelled")

    def _store_raw(self, payload: bytes) -> Optional[str]:
        """保存原始响应，返回**实际存下的**内容哈希；未配置 raw_store 时返回 None。

        哈希只由 :meth:`Repository.store_raw`（底层 ``RawObjectStore``）决定：
        调用方直接拿这个返回值去写外键，就不会出现"引用一个不存在的哈希"
        （``--no-raw`` 时旧代码传 body 指纹 -> 外键违约 -> 该源整事务回滚）。
        """
        if self.raw_store is None:
            return None
        return self.repository.store_raw(payload)


class _RunProgress:
    """抓取阶段的进度累加器（``result_sink`` 的实现）。

    只记两个数并立刻写库：``attempted_sources`` / ``failed_sources``。刻意不缓存整轮结果——
    这正是"抓取期间库里能查到进度"的来源。
    """

    def __init__(self, run_id: str, repository: Repository) -> None:
        self._run_id = run_id
        self._repository = repository
        self._attempted = 0
        self._failed = 0

    def note(self, result: FetchResult) -> None:
        self._attempted += 1
        if result.status not in (FetchStatus.OK, FetchStatus.EMPTY, FetchStatus.NOT_MODIFIED):
            self._failed += 1
        self._repository.note_run_progress(
            self._run_id, attempted=self._attempted, failed=self._failed
        )


def _bump_category(categories: Dict[str, Any], key: str, count: int) -> None:
    """给 ``failure_categories`` 里的计数键加一。

    ``failure_categories`` 的值**不全是整数**（``abandoned`` 是对象），所以非 ``int`` 的旧值
    按 0 处理，不覆盖它、也不假设它。
    """
    previous = categories.get(key, 0)
    categories[key] = (previous if isinstance(previous, int) else 0) + count


def _mark_source_failed(report: AcquisitionReport, result: FetchResult) -> None:
    """把"抓取成功但入库失败"的源从原来的成功桶挪到 ``failed_sources``。

    否则同一源会同时计入 ``successful_sources`` 与 ``failed_sources``，报告自相矛盾。
    """
    if result.status is FetchStatus.OK:
        report.successful_sources = max(0, report.successful_sources - 1)
    elif result.status is FetchStatus.EMPTY:
        report.empty_sources = max(0, report.empty_sources - 1)
    elif result.status is FetchStatus.NOT_MODIFIED:
        report.not_modified_sources = max(0, report.not_modified_sources - 1)
    report.failed_sources += 1


def _run_status(report: AcquisitionReport) -> str:
    """终态映射：有取消 -> ``cancelled``；尝试过的源全部失败 -> ``failed``；否则 ``completed``。"""
    if report.cancelled_sources:
        return "cancelled"
    if report.attempted_sources and report.failed_sources >= report.attempted_sources:
        return "failed"
    return "completed"
