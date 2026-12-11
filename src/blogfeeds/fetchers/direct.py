"""Direct aiohttp fetcher —— 直连，适合无需代理即可访问的源。"""

from __future__ import annotations

import asyncio
from typing import Any, Optional

import aiohttp

from ..config import Settings
from ..fetcher import BaseFetcher, FetchResult, register_fetcher
from ..log import get_logger

logger = get_logger("fetchers.direct")


@register_fetcher("direct")
class DirectFetcher(BaseFetcher):
    """通过 aiohttp 直连抓取。最快，但部分站点在受限网络下不可达。"""

    def __init__(self, settings: Settings, session: Optional[Any] = None) -> None:
        super().__init__(settings=settings, session=session)
        if session is None:
            raise ValueError("DirectFetcher 需要由 core 统一提供的 aiohttp.ClientSession")

    @classmethod
    def is_available(cls, settings: Settings) -> bool:
        return True

    async def fetch(self, url: str) -> FetchResult:
        timeout = aiohttp.ClientTimeout(total=self.settings.http_timeout)
        try:
            async with self.session.get(url, timeout=timeout) as response:
                if response.status != 200:
                    return FetchResult.fail(
                        self.fetcher_name, detail="http_status=%d" % response.status
                    )
                text = await response.text(errors="replace")
                if len(text) < 200:
                    return FetchResult.fail(
                        self.fetcher_name, detail="body_too_short=%d" % len(text)
                    )
                return FetchResult.ok(text, self.fetcher_name, detail="http_status=200")
        except asyncio.TimeoutError:
            return FetchResult.fail(self.fetcher_name, detail="timeout")
        except aiohttp.ClientError as exc:
            return FetchResult.fail(
                self.fetcher_name, detail="client_error=%s" % type(exc).__name__
            )
        except Exception as exc:  # pragma: no cover - 防御性兜底
            logger.debug("direct.unexpected_error", extra={"url": url, "error": repr(exc)})
            return FetchResult.fail(
                self.fetcher_name, detail="unexpected_error=%s" % type(exc).__name__
            )
