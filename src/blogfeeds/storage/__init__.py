"""持久化层（SQLite）：连接/迁移、运行与文章入库、原始响应存储、条件请求状态。

对外入口：
  * :class:`blogfeeds.storage.database.Database`        连接/迁移/完整性检查
  * :class:`blogfeeds.storage.repository.Repository`    运行、尝试、文章增量入库
  * :class:`blogfeeds.storage.raw_store.RawObjectStore` 原始响应内容寻址存储
  * :class:`blogfeeds.storage.sqlite_state.SqliteStateStore` 条件请求状态（StateStore 实现）
"""

from __future__ import annotations

from .database import DEFAULT_DB_RELPATH, Database
from .raw_store import DEFAULT_RAW_DIR_RELPATH, RawObjectStore
from .repository import IngestSummary, Repository
from .sqlite_state import SqliteStateStore

__all__ = [
    "DEFAULT_DB_RELPATH",
    "DEFAULT_RAW_DIR_RELPATH",
    "Database",
    "IngestSummary",
    "RawObjectStore",
    "Repository",
    "SqliteStateStore",
]
