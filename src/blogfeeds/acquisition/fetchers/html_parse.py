"""HTML 解析回退 fetcher —— 占位实现（Phase 0 未启用）。

同 rsshub：注册但不可用，链路自动跳过。
"""

from __future__ import annotations

from ...domain.config import Settings
from ...domain.models import FetchResult
from ..fetcher import BaseFetcher, disabled_result, register_fetcher


@register_fetcher("html_parse")
class HTMLParseFetcher(BaseFetcher):
    """解析站点首页 HTML 寻找 RSS 链接（Phase 2 计划实现）。"""

    @classmethod
    def is_available(cls, settings: Settings) -> bool:
        return False

    async def fetch(self, url: str) -> FetchResult:  # pragma: no cover - 不可用链路
        return disabled_result(self.fetcher_name, url=url)
