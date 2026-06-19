"""Direct aiohttp fetcher — no proxy, fast for accessible feeds."""

import asyncio
import aiohttp
from ..fetcher import BaseFetcher, FetchResult, register_fetcher

TIMEOUT = 15


@register_fetcher("direct")
class DirectFetcher(BaseFetcher):
    """Fetch via aiohttp directly. Fastest, but blocked by GFW for many sites."""

    def __init__(self, session: aiohttp.ClientSession):
        self.session = session

    def fetch(self, url: str) -> FetchResult:
        """Synchronous wrapper — actually runs the async call."""
        try:
            loop = asyncio.get_event_loop()
        except RuntimeError:
            loop = asyncio.new_event_loop()
        return loop.run_until_complete(self._fetch(url))

    async def _fetch(self, url: str) -> FetchResult:
        try:
            async with self.session.get(url, timeout=aiohttp.ClientTimeout(total=TIMEOUT)) as resp:
                if resp.status == 200:
                    text = await resp.text()
                    if len(text) > 200:
                        return FetchResult.ok(text, self.fetcher_name)
        except Exception:
            pass
        return FetchResult.fail(self.fetcher_name)
