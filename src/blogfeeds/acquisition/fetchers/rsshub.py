"""RSSHub 桥接 fetcher —— 占位实现（Phase 0 未启用）。

保持注册以维持链路顺序兼容，但 :meth:`is_available` 恒为 ``False``，
链路会跳过它，**不会**以"永远失败"污染统计。
"""

from __future__ import annotations

from ...domain.config import Settings
from ...domain.models import FetchResult
from ..fetcher import BaseFetcher, disabled_result, register_fetcher


@register_fetcher("rsshub")
class RSSHubFetcher(BaseFetcher):
    """通过自建 RSSHub 实例抓取（Phase 1 计划实现）。"""

    @classmethod
    def is_available(cls, settings: Settings) -> bool:
        # Phase 0 不实现，视为不可用
        return False

    async def fetch(self, url: str) -> FetchResult:  # pragma: no cover - 不可用链路
        return disabled_result(self.fetcher_name, url=url)
