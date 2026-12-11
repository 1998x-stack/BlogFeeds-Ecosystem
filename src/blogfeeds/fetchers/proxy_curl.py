"""curl + HTTP 代理 fetcher —— 受限网络下访问被阻断站点的回退路径。

代理地址来自 ``BLOG_FEEDS_HTTP_PROXY``，未配置时执行**直连** curl，
因此本地可控 HTTP server 也能用于回归测试（不再硬编码 127.0.0.1:7890）。
"""

from __future__ import annotations

import asyncio
import subprocess
from typing import List, Optional

from ..fetcher import BaseFetcher, FetchResult, register_fetcher
from ..log import get_logger

logger = get_logger("fetchers.proxy_curl")

#: 传给 curl 的 TLS 上限：部分老站点不支持 TLS 1.3
TLS_MAX = "1.2"


def build_curl_command(url: str, proxy: Optional[str], timeout: float) -> List[str]:
    """构造 curl 命令（独立函数，便于单元测试锁定参数）。"""
    cmd = ["curl", "-s"]
    if proxy:
        cmd += ["-x", proxy]
    cmd += ["--tls-max", TLS_MAX, "--max-time", "%g" % timeout, url]
    return cmd


@register_fetcher("proxy_curl")
class ProxyCurlFetcher(BaseFetcher):
    """通过子进程 curl 抓取，可选经 HTTP 代理。"""

    async def fetch(self, url: str) -> FetchResult:
        cmd = build_curl_command(url, self.settings.http_proxy, self.settings.http_timeout)
        try:
            proc = await asyncio.to_thread(
                subprocess.run,
                cmd,
                capture_output=True,
                text=True,
                timeout=self.settings.http_timeout + 5,
                check=False,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            return FetchResult.fail(self.fetcher_name, detail="curl_error=%s" % type(exc).__name__)

        if proc.returncode != 0:
            return FetchResult.fail(self.fetcher_name, detail="curl_exit=%d" % proc.returncode)
        body = proc.stdout or ""
        if len(body) < 200:
            return FetchResult.fail(self.fetcher_name, detail="body_too_short=%d" % len(body))
        return FetchResult.ok(body, self.fetcher_name, detail="curl_exit=0")
