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

from ..config import Settings
from ..fetcher import BaseFetcher, FetchResult, register_fetcher
from ..log import get_logger

logger = get_logger("fetchers.node_rotate")

TLS_MAX = "1.2"
TIMEOUT = 10


@register_fetcher("node_rotate")
class NodeRotateFetcher(BaseFetcher):
    """通过 ClashX API 轮换跨区域代理节点抓取。"""

    _current_node: Optional[str] = None

    @classmethod
    def is_available(cls, settings: Settings) -> bool:
        return settings.clash_configured

    async def fetch(self, url: str) -> FetchResult:
        if not self.settings.clash_configured:  # pragma: no cover - 由 build_chain 拦截
            return FetchResult.fail(self.fetcher_name, detail="not_configured")

        for node in self.settings.clash_nodes:
            if node != NodeRotateFetcher._current_node:
                await self._switch_node(node)
            body = await self._curl_fetch(url)
            if body:
                return FetchResult.ok(body, "%s:%s" % (self.fetcher_name, node))
        return FetchResult.fail(self.fetcher_name, detail="all_nodes_failed")

    def _switch_cmd(self, node: str) -> List[str]:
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
                subprocess.run, self._switch_cmd(node), capture_output=True, timeout=5, check=False
            )
            NodeRotateFetcher._current_node = node
            logger.debug("node_rotate.switched", extra={"node": node})
        except (OSError, subprocess.SubprocessError) as exc:
            logger.debug("node_rotate.switch_failed", extra={"error": type(exc).__name__})

    async def _curl_fetch(self, url: str) -> Optional[str]:
        cmd = ["curl", "-s"]
        if self.settings.http_proxy:
            cmd += ["-x", self.settings.http_proxy]
        cmd += ["--tls-max", TLS_MAX, "--max-time", str(TIMEOUT), url]
        try:
            proc = await asyncio.to_thread(
                subprocess.run,
                cmd,
                capture_output=True,
                text=True,
                timeout=TIMEOUT + 5,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            return None
        if proc.returncode == 0 and len(proc.stdout or "") > 200:
            return proc.stdout
        return None
