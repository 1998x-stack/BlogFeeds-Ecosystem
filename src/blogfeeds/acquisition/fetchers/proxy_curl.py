"""curl + HTTP 代理 fetcher —— 受限网络下访问被阻断站点的回退路径。

代理地址来自 ``BLOG_FEEDS_HTTP_PROXY``，未配置时执行**直连** curl，
因此本地可控 HTTP server 也能用于回归测试（不再硬编码 127.0.0.1:7890）。

关键修复（D6）：传输层必须回报真实 HTTP 状态码。历史上用 ``curl -s``，
404 的退出码也是 0，导致错误页被当作 Feed 内容。

DNS 绑定（G36）与代理的限制
---------------------------
``fetch()`` 先过 :class:`UrlPolicy`（静态 + 解析 + 网段校验），**再**决定怎么调 curl：

* 没有代理时把已校验地址传给 ``--resolve``，让 curl 不再自己解析主机名；
* 有代理时**无法**钉住——解析发生在代理侧，这一条作为残余风险记录在
  ``docs/evidence/P2/critical-hardening.md``，代理路径只用于手工排障；
* 两种情况下 curl 都不自动跟随重定向（``--max-redirs 0``，不加 ``-L``）：
  3xx 原样回报为 HTTP 状态，由调用方决定是否重新过策略。
"""

from __future__ import annotations

from typing import Optional, Tuple

from ...domain.models import FetchResult, FetchStatus
from ...domain.url_policy import UrlPolicyError
from ...runtime.logging import get_logger
from .. import curl_transport
from ..fetcher import BaseFetcher, evaluate_response, register_fetcher

logger = get_logger("fetchers.proxy_curl")


@register_fetcher("proxy_curl")
class ProxyCurlFetcher(BaseFetcher):
    """通过子进程 curl 抓取，可选经 HTTP 代理。"""

    async def fetch(self, url: str) -> FetchResult:
        """抓取 ``url``：先过 URL 策略，再拉起 curl。

        Args:
            url: 目标 URL。

        Returns:
            :class:`FetchResult`。策略拒绝在**子进程启动之前**就返回。
        """
        try:
            resolved = await self.url_policy.resolve_and_validate(url)
        except UrlPolicyError as exc:
            return FetchResult.fail(
                self.fetcher_name,
                FetchStatus.POLICY_BLOCKED,
                url=url,
                error_code=exc.reason,
                error_message=str(exc),
                detail=exc.reason,
            )
        except OSError as exc:  # DNS 失败
            return FetchResult.fail(
                self.fetcher_name,
                FetchStatus.NETWORK_ERROR,
                url=url,
                error_code="dns_error",
                error_message=str(exc),
                detail="dns_error",
            )

        response = await curl_transport.fetch_text(
            url,
            self.settings.http_proxy,
            self.settings.http_timeout,
            resolve=self._pin(resolved.host, resolved.connect_port, resolved.addresses),
        )
        if response.exit_code == -1:
            return FetchResult.fail(
                self.fetcher_name,
                FetchStatus.NETWORK_ERROR,
                url=url,
                detail="curl_error=%s" % (response.error or "unknown"),
            )
        if response.http_status is None:
            return FetchResult.fail(
                self.fetcher_name,
                FetchStatus.NETWORK_ERROR,
                url=url,
                detail="no_http_status exit=%d" % response.exit_code,
            )
        return evaluate_response(
            self.fetcher_name, url, response.body, response.http_status, self.settings
        )

    def _pin(
        self, host: str, port: int, addresses: Tuple[str, ...]
    ) -> Optional[Tuple[str, int, str]]:
        """返回 ``--resolve`` 的取值；有代理时返回 ``None``（代理侧解析，钉不住）。"""
        if self.settings.http_proxy:
            logger.debug("curl.pin_skipped", extra={"url_host": host, "reason": "proxy"})
            return None
        return (host, port, addresses[0])
