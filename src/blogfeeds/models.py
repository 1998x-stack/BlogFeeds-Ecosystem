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
from enum import Enum
from typing import List, Optional, Tuple


class FetchStatus(str, Enum):
    """一次抓取尝试的最终状态。

    继承 ``str`` 以便直接序列化为日志/JSON 值（``FetchStatus.OK == "ok"``）。
    """

    #: 成功：HTTP 200 + 合法 Feed + 至少一条条目
    OK = "ok"
    #: 成功：HTTP 200 + 合法 Feed + 零条目（合法空 Feed，不是失败）
    EMPTY = "empty"
    #: 失败：能解析出条目，但解析器报告文档损坏（如被截断的 XML）
    MALFORMED = "malformed"
    #: 失败：返回内容不是 Feed（HTML 错误页、纯文本、空响应…）
    NOT_A_FEED = "not_a_feed"
    #: 失败：HTTP 状态码非 2xx
    HTTP_ERROR = "http_error"
    #: 失败：超时
    TIMEOUT = "timeout"
    #: 失败：网络/连接错误
    NETWORK_ERROR = "network_error"
    #: 未尝试：fetcher 在当前配置下不可用
    DISABLED = "disabled"

    @property
    def is_success(self) -> bool:
        return self in SUCCESS_STATUSES

    def __str__(self) -> str:  # pragma: no cover - 便于日志可读
        return self.value


#: 唯一的"成功"状态集合。任何统计/退出码判断都必须只用它，禁止散落 ``== "ok"``。
SUCCESS_STATUSES = frozenset({FetchStatus.OK, FetchStatus.EMPTY})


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
    fetcher: str
    url: str = ""
    http_status: Optional[int] = None
    content: Optional[str] = None
    inspection: Optional[FeedInspection] = None
    detail: str = ""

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
        url: str = "",
        http_status: Optional[int] = None,
        inspection: Optional[FeedInspection] = None,
        status: Optional[FetchStatus] = None,
        detail: str = "",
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
        )

    @classmethod
    def fail(
        cls,
        fetcher: str = "unknown",
        status: FetchStatus = FetchStatus.NETWORK_ERROR,
        *,
        url: str = "",
        http_status: Optional[int] = None,
        content: Optional[str] = None,
        inspection: Optional[FeedInspection] = None,
        detail: str = "",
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
    """一条 Feed 条目。字段已做空值归一，可直接渲染为 Markdown 列表项。"""

    title: str
    link: str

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
