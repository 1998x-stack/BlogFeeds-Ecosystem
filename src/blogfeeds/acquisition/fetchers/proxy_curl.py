"""curl + HTTP 代理 fetcher —— 受限网络下访问被阻断站点的回退路径。

代理地址来自 ``BLOG_FEEDS_HTTP_PROXY``，未配置时执行**直连** curl，
因此本地可控 HTTP server 也能用于回归测试（不再硬编码 127.0.0.1:7890）。

关键修复（D6）：传输层必须回报真实 HTTP 状态码。历史上用 ``curl -s``，
404 的退出码也是 0，导致错误页被当作 Feed 内容。
"""

from __future__ import annotations

from ...domain.models import FetchResult, FetchStatus
from ...runtime.logging import get_logger
from .. import curl_transport
from ..fetcher import BaseFetcher, evaluate_response, register_fetcher

logger = get_logger("fetchers.proxy_curl")


@register_fetcher("proxy_curl")
class ProxyCurlFetcher(BaseFetcher):
    """通过子进程 curl 抓取，可选经 HTTP 代理。"""

    async def fetch(self, url: str) -> FetchResult:
        response = await curl_transport.fetch_text(
            url, self.settings.http_proxy, self.settings.http_timeout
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
