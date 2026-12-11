"""ClashX 多节点轮换 fetcher。

通过 ClashX REST API 在不同地区的代理节点之间切换后重试，
用于绕开"按节点 IP 封锁"的场景。

安全约束
--------
* 凭据、端点、分组、节点清单全部来自环境变量（见 ``.env.example``），
  本模块**不保存任何凭据，也没有任何默认凭据**。
* 配置缺失时 :meth:`NodeRotateFetcher.is_available` 返回 ``False``，
  链路会直接跳过它（不会被算作抓取失败，也不会发起任何请求）。
* 凭据只出现在子进程参数里，永不进入日志或返回值。
"""

from __future__ import annotations

import asyncio
import json
import subprocess
import urllib.parse
from typing import List, Optional

from .. import curl_transport
from ..config import Settings
from ..fetcher import BaseFetcher, evaluate_response, register_fetcher
from ..log import get_logger
from ..models import FetchResult, FetchStatus

logger = get_logger("fetchers.node_rotate")

SWITCH_TIMEOUT = 5


@register_fetcher("node_rotate")
class NodeRotateFetcher(BaseFetcher):
    """通过 ClashX API 轮换跨区域代理节点抓取。"""

    _current_node: Optional[str] = None

    @classmethod
    def is_available(cls, settings: Settings) -> bool:
        return settings.clash_configured

    async def fetch(self, url: str) -> FetchResult:
        if not self.settings.clash_configured:  # pragma: no cover - 由 build_chain 拦截
            return FetchResult.fail(
                self.fetcher_name, FetchStatus.DISABLED, url=url, detail="not_configured"
            )

        last: Optional[FetchResult] = None
        for node in self.settings.clash_nodes:
            if node != NodeRotateFetcher._current_node:
                await self._switch_node(node)
            response = await curl_transport.fetch_text(
                url, self.settings.http_proxy, self.settings.http_timeout
            )
            if response.transport_ok and response.http_status is not None:
                result = evaluate_response(
                    "%s:%s" % (self.fetcher_name, node),
                    url,
                    response.body,
                    response.http_status,
                    self.settings,
                )
                if result.is_success:
                    return result
                last = result
            else:
                last = FetchResult.fail(
                    "%s:%s" % (self.fetcher_name, node),
                    FetchStatus.NETWORK_ERROR,
                    url=url,
                    detail=response.error or "transport_failed",
                )
        return last or FetchResult.fail(
            self.fetcher_name, FetchStatus.NETWORK_ERROR, url=url, detail="all_nodes_failed"
        )

    def switch_command(self, node: str) -> List[str]:
        """构造切换节点的 curl 命令（凭据只出现在返回值中，不落日志）。"""
        group = urllib.parse.quote(self.settings.clash_group or "GLOBAL")
        base = (self.settings.clash_api_url or "").rstrip("/")
        secret = self.settings.clash_api_secret.reveal() if self.settings.clash_api_secret else ""
        return [
            "curl",
            "-s",
            "-X",
            "PUT",
            "%s/proxies/%s" % (base, group),
            "-H",
            "Authorization: Bearer %s" % secret,
            "-H",
            "Content-Type: application/json",
            "-d",
            json.dumps({"name": node}, ensure_ascii=False),
            "--max-time",
            "3",
        ]

    async def _switch_node(self, node: str) -> None:
        try:
            await asyncio.to_thread(
                subprocess.run,
                self.switch_command(node),
                capture_output=True,
                timeout=SWITCH_TIMEOUT,
                check=False,
            )
            NodeRotateFetcher._current_node = node
            logger.debug("node_rotate.switched", extra={"node": node})
        except (OSError, subprocess.SubprocessError) as exc:
            logger.debug("node_rotate.switch_failed", extra={"error": type(exc).__name__})
