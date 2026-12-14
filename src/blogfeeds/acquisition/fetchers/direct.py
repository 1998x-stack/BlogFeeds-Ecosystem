"""Direct aiohttp fetcher —— 直连，适合无需代理即可访问的源。

为什么抓取走 :class:`AsyncHttpClient` 而不是 ``self.session.get(url)``（G36）
-----------------------------------------------------------------
直接 ``self.session.get(url)`` 会把主机名交给 aiohttp 再解析一次：URL 策略校验的地址
与实际连接的地址因此可以不同（DNS rebinding），而且 ``allow_redirects`` 默认 ``True``，
连"逐跳校验"都没有。现在 ``fetch()`` 把**共享的** ``self.session`` 交给
:class:`AsyncHttpClient`：每跳重新校验并把地址钉进 session 级钉住表，不自动跟随重定向。

``session`` 参数仍由链装配点传入（D1 变异测试锁定其构造签名，且
``test_every_registered_fetcher_shares_one_constructor_signature`` 断言
``instance.session is session``）——一次运行只有一个 session。
"""

from __future__ import annotations

from typing import Any, Optional

from ...domain.config import Settings
from ...domain.models import FetchResult, FetchStatus
from ...runtime.logging import get_logger
from ..async_http import AsyncHttpClient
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
        """抓取 ``url``：先过 URL 策略，再经钉住连接器发请求。

        Args:
            url: 目标 URL。

        Returns:
            :class:`FetchResult`。策略拒绝直接映射为该失败（不误报成数据问题）。
        """
        async with AsyncHttpClient(
            self.settings,
            self.url_policy,
            session=self.session,
            pinned_resolver=self.pinned_resolver,
        ) as client:
            response = await client.get(url)

        if response.failure is not None:
            return FetchResult.fail(
                self.fetcher_name,
                response.failure,
                url=url,
                http_status=response.status or None,
                error_code=response.error_code,
                error_message=response.error_message,
                detail=response.error_code or response.failure.value,
            )
        if response.failure is None and response.status == 0:  # pragma: no cover - 防御性兜底
            return FetchResult.fail(
                self.fetcher_name,
                FetchStatus.NETWORK_ERROR,
                url=url,
                detail="empty_response",
            )

        body = response.body.decode("utf-8", errors="replace")
        return evaluate_response(self.fetcher_name, url, body, response.status, self.settings)
