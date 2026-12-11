"""领域契约：跨模块共享的数据结构。

本模块是"数据契约"的唯一来源，任何跨层传递的结构都必须在此定义：
  * :class:`FeedEntry`      单条 Feed 条目
  * :class:`SourceOutcome`  单个信源在一次运行中的结果
  * :class:`RunReport`      一次运行的汇总（退出码由它派生）
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import List, Tuple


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
