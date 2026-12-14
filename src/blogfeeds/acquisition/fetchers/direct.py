"""Direct aiohttp fetcher —— 直连，适合无需代理即可访问的源。"""

from __future__ import annotations

import asyncio
from typing import Any, Optional

import aiohttp

from ...domain.config import Settings
from ...domain.models import FetchResult, FetchStatus
from ...runtime.logging import get_logger
from ..fetcher import BaseFetcher, evaluate_response, register_fetcher

logger = get_logger("fetchers.direct")


@register_fetcher("direct")
class DirectFetcher(BaseFetcher):
    """通过 aiohttp 直连抓取。最快，但部分站点在受限网络下不可达。"""

    def __init__(self, settings: Settings, session: Optional[Any] = None) -> None:
        super().__init__(settings=settings, session=session)
        if session is None:
            raise ValueError("DirectFetcher 需要由 core 统一提供的 aiohttp.ClientSession")

    async def fetch(self, url: str) -> FetchResult:
        timeout = aiohttp.ClientTimeout(total=self.settings.http_timeout)
        try:
            async with self.session.get(url, timeout=timeout) as response:
                http_status = response.status
                body = await response.text(errors="replace")
        except asyncio.TimeoutError:
            return FetchResult.fail(
                self.fetcher_name, FetchStatus.TIMEOUT, url=url, detail="timeout"
            )
        except aiohttp.ClientError as exc:
            return FetchResult.fail(
                self.fetcher_name,
                FetchStatus.NETWORK_ERROR,
                url=url,
                detail="client_error=%s" % type(exc).__name__,
            )
        except Exception as exc:  # pragma: no cover - 防御性兜底
            logger.debug("direct.unexpected_error", extra={"url": url, "error": repr(exc)})
            return FetchResult.fail(
                self.fetcher_name,
                FetchStatus.NETWORK_ERROR,
                url=url,
                detail="unexpected_error=%s" % type(exc).__name__,
            )

        return evaluate_response(self.fetcher_name, url, body, http_status, self.settings)
