"""领域契约：跨模块共享的数据结构。

本模块是"数据契约"的唯一来源，任何跨层传递的结构都必须在此定义：
  * :class:`FetchStatus`    抓取结果的显式状态（唯一事实来源）
  * :class:`FeedInspection` 一次 Feed 解析的完整结论
  * :class:`FetchResult`    一次抓取尝试的结果（传输层 + 解析层）
  * :class:`FeedEntry`      单条 Feed 条目
  * :class:`SourceOutcome`  单个信源在一次运行中的结果
  * :class:`RunReport`      一次运行的汇总（退出码由它派生）

状态模型（P0 契约）
------------------
旧实现用一个 ``success: bool`` 表示一切，导致三类误判：
  * 非法 Feed（截断 XML）被当成成功（D5）
  * HTTP 404 响应体被当成成功（D6）
  * 合法空 Feed 被当成失败（D7）

现在改为显式枚举，并且：
  * **成功** 只有两种：``OK``（有条目）、``EMPTY``（语法合法但零条目）
  * ``MALFORMED``（解析器报警）、``NOT_A_FEED``（拿到的是 HTML/垃圾）
    都是**失败**，且必须在报告里可区分。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from typing import List, Optional, Tuple


class FetchStatus(str, Enum):
    """一次抓取尝试的最终状态。

    继承 ``str`` 以便直接序列化为日志/JSON 值（``FetchStatus.OK == "ok"``）。
    """

    #: 成功：HTTP 200 + 合法 Feed + 至少一条条目（``SUCCESS`` 是同一语义的别名）
    OK = "ok"
    SUCCESS = "ok"
    #: 成功：HTTP 200 + 合法 Feed + 零条目（合法空 Feed，不是失败）
    EMPTY = "empty"
    EMPTY_FEED = "empty"
    #: 成功：条件请求命中 HTTP 304，内容未变化（无需重复入库）
    NOT_MODIFIED = "not_modified"
    #: 失败：能解析出条目，但解析器报告文档损坏（如被截断的 XML）
    MALFORMED = "malformed"
    #: 失败：返回内容不是 Feed（HTML 错误页、纯文本、空响应…）
    NOT_A_FEED = "not_a_feed"
    #: 失败：解析阶段抛异常（与"不是 Feed"区分：这是缺陷，不是外部输入问题）
    PARSE_ERROR = "parse_error"
    #: 失败：HTTP 状态码非 2xx
    HTTP_ERROR = "http_error"
    #: 失败：被限流（HTTP 429）
    RATE_LIMITED = "rate_limited"
    #: 失败：超时
    TIMEOUT = "timeout"
    #: 失败：网络/连接错误
    NETWORK_ERROR = "network_error"
    #: 失败：TLS 握手/证书错误
    TLS_ERROR = "tls_error"
    #: 失败：被 URL 安全策略拒绝（SSRF/私有网段/非法 scheme/超大响应）
    POLICY_BLOCKED = "policy_blocked"
    #: 失败：运行被取消（用户中断或整体时间预算耗尽）
    CANCELLED = "cancelled"
    #: 未尝试：fetcher/信源在当前配置下不可用或已禁用
    DISABLED = "disabled"

    @property
    def is_success(self) -> bool:
        return self in SUCCESS_STATUSES

    def __str__(self) -> str:  # pragma: no cover - 便于日志可读
        return self.value


#: 唯一的"成功"状态集合。任何统计/退出码判断都必须只用它，禁止散落 ``== "ok"``。
#: NOT_MODIFIED 也算成功：条件请求确认"没有变化"，无需任何后续处理。
SUCCESS_STATUSES = frozenset({FetchStatus.OK, FetchStatus.EMPTY, FetchStatus.NOT_MODIFIED})

#: 可重试的状态（由 RetryPolicy 使用；POLICY_BLOCKED/PARSE_ERROR 等为永久失败）
RETRYABLE_STATUSES = frozenset(
    {FetchStatus.TIMEOUT, FetchStatus.NETWORK_ERROR, FetchStatus.RATE_LIMITED}
)


@dataclass(frozen=True)
class FeedInspection:
    """一次 Feed 解析的完整结论（纯数据，不含抓取细节）。"""

    #: 内容是否被识别为一种 Feed 格式（RSS 0.9x/1.0/2.0、Atom）
    is_feed: bool
    #: 解析器是否报告文档损坏（feedparser 的 bozo 标志）
    malformed: bool
    #: Feed 格式版本，如 ``rss20`` / ``atom10``；空串表示未识别
    version: str = ""
    entries: Tuple[FeedEntry, ...] = ()
    detail: str = ""

    @property
    def entry_count(self) -> int:
        return len(self.entries)


@dataclass(frozen=True)
class FetchResult:
    """一次抓取尝试的结果。

    构造请使用 :meth:`ok` / :meth:`fail`，不要直接 new——
    这样状态与字段的对应关系（如 ``OK`` 必须带条目）集中在两处。

    注意：``ok`` 是 **类方法工厂**（历史兼容），判断成功请用
    :attr:`is_success` 或 :attr:`status`。
    """

    status: FetchStatus
    fetcher: str = ""
    url: str = ""
    http_status: Optional[int] = None
    content: Optional[str] = None
    inspection: Optional[FeedInspection] = None
    detail: str = ""
    # ── P1 采集引擎字段 ──
    source_id: str = ""
    final_url: Optional[str] = None
    content_hash: Optional[str] = None
    content_type: Optional[str] = None
    #: 本次响应在原始响应存储里的内容哈希；未存原文（如 ``--no-raw``）时为 ``None``。
    #: 入库只能引用这个值（或 NULL）——见 ``IngestionRunner._store_raw``。
    raw_object_hash: Optional[str] = None
    elapsed_ms: int = 0
    attempt_count: int = 0
    error_code: Optional[str] = None
    error_message: Optional[str] = None
    retry_after_seconds: Optional[float] = None

    @property
    def requested_url(self) -> str:
        """首次请求的 URL（重定向前的地址）。"""
        return self.url

    @property
    def is_success(self) -> bool:
        return self.status.is_success

    @property
    def entries(self) -> Tuple[FeedEntry, ...]:
        return self.inspection.entries if self.inspection else ()

    @classmethod
    def ok(
        cls,
        content: str,
        fetcher: str = "unknown",
        *,
        source_id: str = "",
        url: str = "",
        http_status: Optional[int] = None,
        inspection: Optional[FeedInspection] = None,
        status: Optional[FetchStatus] = None,
        detail: str = "",
        final_url: Optional[str] = None,
        content_hash: Optional[str] = None,
        content_type: Optional[str] = None,
        raw_object_hash: Optional[str] = None,
        elapsed_ms: int = 0,
        attempt_count: int = 0,
    ) -> FetchResult:
        """构造成功结果（``status`` 缺省时按是否有条目推断）。"""
        if status is None:
            status = FetchStatus.OK if (inspection and inspection.entries) else FetchStatus.EMPTY
        return cls(
            status=status,
            fetcher=fetcher,
            url=url,
            http_status=http_status,
            content=content,
            inspection=inspection,
            detail=detail,
            source_id=source_id,
            final_url=final_url,
            content_hash=content_hash,
            content_type=content_type,
            raw_object_hash=raw_object_hash,
            elapsed_ms=elapsed_ms,
            attempt_count=attempt_count,
        )

    @classmethod
    def fail(
        cls,
        fetcher: str = "unknown",
        status: FetchStatus = FetchStatus.NETWORK_ERROR,
        *,
        source_id: str = "",
        url: str = "",
        http_status: Optional[int] = None,
        content: Optional[str] = None,
        inspection: Optional[FeedInspection] = None,
        detail: str = "",
        final_url: Optional[str] = None,
        content_hash: Optional[str] = None,
        content_type: Optional[str] = None,
        elapsed_ms: int = 0,
        attempt_count: int = 0,
        error_code: Optional[str] = None,
        error_message: Optional[str] = None,
        retry_after_seconds: Optional[float] = None,
    ) -> FetchResult:
        """构造失败结果。"""
        return cls(
            status=status,
            fetcher=fetcher,
            url=url,
            http_status=http_status,
            content=content,
            inspection=inspection,
            detail=detail,
            source_id=source_id,
            final_url=final_url,
            content_hash=content_hash,
            content_type=content_type,
            elapsed_ms=elapsed_ms,
            attempt_count=attempt_count,
            error_code=error_code,
            error_message=error_message,
            retry_after_seconds=retry_after_seconds,
        )

    def __repr__(self) -> str:
        return "<FetchResult %s status=%s http=%s detail=%r>" % (
            self.fetcher,
            self.status.value,
            self.http_status,
            self.detail,
        )


@dataclass(frozen=True)
class FeedEntry:
    """一条 Feed 条目。

    前两个字段是历史契约（Markdown 渲染只用它们）；其余为 P1 增量处理所需的
    可选字段，缺省为空/None，**不得**用抓取时间伪造发布时间。

    Attributes:
        title: 标题（缺失时为 "No Title"）。
        link: 链接（缺失时为 "#"）。
        external_id: Feed 提供的 GUID/ID（仅在同一信源内有意义）。
        author: 作者。
        published_at: 发布时间（timezone-aware UTC；未知为 None）。
        updated_at: 更新时间（timezone-aware UTC；未知为 None）。
        summary: 摘要/正文片段（纯文本，未渲染 HTML）。
    """

    title: str
    link: str
    external_id: Optional[str] = None
    author: Optional[str] = None
    published_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None
    summary: Optional[str] = None
    feed_content: Optional[str] = None

    def as_markdown(self) -> str:
        # 标题中的方括号会破坏 Markdown 链接语法，做最小转义
        safe_title = self.title.replace("[", "\\[").replace("]", "\\]")
        return "- [%s](%s)" % (safe_title, self.link)


#: 单个信源的结果分类（字符串常量，便于写进 index.json / 日志）
OUTCOME_OK = "ok"
OUTCOME_EMPTY = "empty"
OUTCOME_FAILED = "failed"


@dataclass(frozen=True)
class SourceOutcome:
    """单个信源的抓取结果。"""

    folder: str
    outcome: str
    entries: int = 0
    fetcher: str = ""
    detail: str = ""

    @property
    def ok(self) -> bool:
        return self.outcome == OUTCOME_OK


@dataclass
class RunReport:
    """一次运行的汇总报告，是退出码与统计的唯一依据。"""

    run_date: str
    total: int = 0
    outcomes: List[SourceOutcome] = field(default_factory=list)

    def add(self, outcome: SourceOutcome) -> None:
        self.outcomes.append(outcome)

    def _filter(self, kind: str) -> Tuple[SourceOutcome, ...]:
        return tuple(o for o in self.outcomes if o.outcome == kind)

    @property
    def succeeded(self) -> Tuple[SourceOutcome, ...]:
        return self._filter(OUTCOME_OK)

    @property
    def empty(self) -> Tuple[SourceOutcome, ...]:
        return self._filter(OUTCOME_EMPTY)

    @property
    def failed(self) -> Tuple[SourceOutcome, ...]:
        return self._filter(OUTCOME_FAILED)

    @property
    def entries_written(self) -> int:
        return sum(o.entries for o in self.outcomes)
