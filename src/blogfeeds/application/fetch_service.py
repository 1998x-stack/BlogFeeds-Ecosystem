"""采集 + 持久化流水线（P1-C）。

把 :class:`blogfeeds.acquisition.AcquisitionService` 与 SQLite 仓储连起来：

```text
IngestionRunner.run()
  ├─ repository.sync_sources()        信源快照入库
  ├─ repository.start_run()           运行记录（running）
  ├─ AcquisitionService.run()         并发抓取（带 SqliteStateStore 条件请求）
  │    └─ raw_sink -> raw_objects     原始响应内容寻址落盘
  ├─ 逐源：record_attempt()           每次尝试都可追踪
  ├─ 逐源：ingest_source()            文章身份/版本/观察增量入库（单事务）
  └─ repository.finish_run()          运行汇总写回
```
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Callable, Optional, Sequence

from ..acquisition import normalize
from ..acquisition.service import AcquisitionPolicy, AcquisitionReport, AcquisitionService
from ..acquisition.state import utcnow
from ..domain.config import Settings
from ..domain.models import FetchStatus
from ..domain.sources import FeedSource, SourceRegistry
from ..domain.url_policy import UrlPolicy
from ..runtime.logging import get_logger
from ..storage.database import DEFAULT_DB_RELPATH, Database
from ..storage.raw_store import DEFAULT_RAW_DIR_RELPATH, RawObjectStore
from ..storage.repository import IngestSummary, Repository
from ..storage.sqlite_state import SqliteStateStore

logger = get_logger("ingest")


@dataclass
class IngestionResult:
    """一次"采集 + 入库"的完整结果。"""

    report: AcquisitionReport
    ingest: IngestSummary


class IngestionRunner:
    """把采集结果增量写入 SQLite。

    Args:
        settings: 全局配置。
        registry: 信源注册表。
        database: 已迁移的数据库（也可传未迁移的，由 :meth:`ensure_schema` 处理）。
        policy: 采集策略。
        url_policy: URL 安全策略（测试可精确放行 fixture 主机）。
        raw_store: 原始响应存储；None 表示不保存正文。
        clock: 时间来源（测试可注入）。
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
        """执行一轮采集并增量入库。"""
        self.ensure_schema()
        self.repository.sync_sources(self.registry.all())

        service = AcquisitionService(
            settings=self.settings,
            registry=self.registry,
            policy=self.policy,
            url_policy=self.url_policy,
            state_store=self.state_store,
            raw_sink=self._store_raw,
            # 条件请求状态留到“真的入库成功”之后才提交（见下方 commit_state）
            defer_state_commit=True,
        )
        # run_id 由 service 生成（可注入），随后立刻写运行记录，
        # 这样 article_observations 的外键在入库时一定已满足。
        report = await service.run(sources=sources, run_id=run_id)

        observed_at = self.clock()
        total = IngestSummary()
        self._start_run(report)
        for result in report.source_results:
            self.repository.record_attempt(
                run_id=report.run_id,
                source_id=result.source_id,
                attempt_number=result.attempt_count or 1,
                status=result.status.value,
                http_status=result.http_status,
                error_code=result.error_code,
                error_message=result.error_message,
                elapsed_ms=result.elapsed_ms,
                content_hash=result.content_hash,
            )
            if result.status not in (FetchStatus.OK, FetchStatus.EMPTY):
                # 没有内容要入库（失败 / 304 / 取消）：这次尝试本身就是全部后果
                service.commit_state(result.source_id)
                continue
            if result.inspection is None:  # pragma: no cover - 成功必有解析结果
                service.commit_state(result.source_id)
                continue
            candidates = normalize.to_candidates(result.source_id, result.inspection, observed_at)
            total.merge(
                self.repository.ingest_source(
                    run_id=report.run_id,
                    source_id=result.source_id,
                    candidates=candidates,
                    # 只能引用真正落盘的原文；--no-raw 时是 None（写 NULL）
                    raw_object_hash=result.raw_object_hash,
                    observed_at=observed_at,
                )
            )
            # 入库事务提交后才允许推进 ETag：此刻崩溃也不会让下一轮误 304，
            # 那批条目因此不会永久丢失（旧顺序先写状态、后入库）。
            service.commit_state(result.source_id)

        report.new_articles = total.new_articles
        report.updated_articles = total.updated_articles
        # 身份冲突计数在这里并入 report —— **不要**把这段挪进 finish_run()：Task 4 会重写运行
        # 生命周期（start_run/finish_run 不再是"最后一次性写回"），放进 finish_run() 的合并
        # 会被那次重写静静丢掉。
        for kind, count in total.identity_conflicts.items():
            key = "identity_conflict_%s" % kind
            report.failure_categories[key] = report.failure_categories.get(key, 0) + count
        self.repository.finish_run(report)
        logger.info(
            "ingest.done",
            extra={
                "run_id": report.run_id,
                "new": total.new_articles,
                "updated": total.updated_articles,
                "unchanged": total.unchanged_articles,
                "identity_conflicts": dict(sorted(total.identity_conflicts.items())),
            },
        )
        return IngestionResult(report=report, ingest=total)

    # ── 内部 ─────────────────────────────────────────────────
    def _store_raw(self, payload: bytes) -> Optional[str]:
        """保存原始响应，返回**实际存下的**内容哈希；未配置 raw_store 时返回 None。

        哈希只由 :meth:`Repository.store_raw`（底层 ``RawObjectStore``）决定：
        调用方直接拿这个返回值去写外键，就不会出现“引用一个不存在的哈希”
        （``--no-raw`` 时旧代码传 body 指纹 -> 外键违约 -> 该源整事务回滚）。
        """
        if self.raw_store is None:
            return None
        return self.repository.store_raw(payload)

    def _start_run(self, report: AcquisitionReport) -> None:
        """运行结束后补写运行记录（保证 run_id 可用，且失败也能留痕）。"""
        self.repository.start_run(report.run_id, report.started_at, report)
