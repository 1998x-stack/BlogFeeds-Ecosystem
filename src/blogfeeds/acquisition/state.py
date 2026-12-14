"""条件请求状态存储（ETag / Last-Modified）与运行时状态。

抽象出 Protocol 是为了让 P1-B 的采集引擎在没有数据库时也能测试
（:class:`InMemoryStateStore`），P1-C 再提供 SQLite 实现。

约定（需求 7.5）
----------------
* 只有**成功验证并持久化内容之后**才提交新的验证器状态；
* 收到非法 Feed（``not_a_feed`` / ``malformed`` / ``parse_error``）时**不得**
  把新的 ETag 写进去——否则下次会拿到 304 而永远无法恢复正确内容；
* 304 只更新"检查时间"，不产生新文章版本。
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime, timezone
from typing import Dict, Optional, Protocol


@dataclass(frozen=True)
class SourceState:
    """单个信源的运行时状态（与配置分离，配置不可变、状态可变）。

    Attributes:
        source_id: 信源 ID。
        etag: 上次成功响应的 ``ETag``。
        last_modified: 上次成功响应的 ``Last-Modified``。
        content_hash: 上次成功入库内容的 SHA-256（十六进制）。
        last_checked_at: 上次**尝试**检查的时间（含失败）。
        last_success_at: 上次成功（含 304）的时间。
        consecutive_failures: 连续失败次数（成功后归零）。
        last_status: 上次的分类状态字符串（便于 `sources health`）。
    """

    source_id: str
    etag: Optional[str] = None
    last_modified: Optional[str] = None
    content_hash: Optional[str] = None
    last_checked_at: Optional[datetime] = None
    last_success_at: Optional[datetime] = None
    consecutive_failures: int = 0
    last_status: Optional[str] = None

    def with_check(
        self,
        *,
        status: str,
        checked_at: datetime,
        etag: Optional[str] = None,
        last_modified: Optional[str] = None,
        content_hash: Optional[str] = None,
        success: bool = False,
    ) -> SourceState:
        """返回"完成一次检查后"的新状态。"""
        return replace(
            self,
            etag=etag if etag is not None else self.etag,
            last_modified=last_modified if last_modified is not None else self.last_modified,
            content_hash=content_hash if content_hash is not None else self.content_hash,
            last_checked_at=checked_at,
            last_success_at=checked_at if success else self.last_success_at,
            consecutive_failures=0 if success else self.consecutive_failures + 1,
            last_status=status,
        )


class StateStore(Protocol):
    """状态存储接口（P1-C 用 SQLite 实现）。"""

    def get(self, source_id: str) -> SourceState:
        """返回状态；不存在时返回"空状态"（不返回 None，避免调用方散落判空）。"""
        ...

    def put(self, state: SourceState) -> None: ...


class InMemoryStateStore:
    """内存实现（测试与"无数据库"模式使用）。"""

    def __init__(self) -> None:
        self._states: Dict[str, SourceState] = {}

    def get(self, source_id: str) -> SourceState:
        return self._states.get(source_id, SourceState(source_id=source_id))

    def put(self, state: SourceState) -> None:
        self._states[state.source_id] = state

    def all(self) -> Dict[str, SourceState]:
        return dict(self._states)


def utcnow() -> datetime:
    """当前 UTC 时间（timezone-aware）。"""
    return datetime.now(timezone.utc)
