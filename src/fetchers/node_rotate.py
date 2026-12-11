"""ClashX multi-node rotation fetcher.

Uses the ClashX REST API to switch proxy nodes across regions, then retries the
request through the proxy. This defeats per-node IP blocking.

安全约束
--------
* 本模块**不保存任何凭据**。API secret、API 地址、分组名、节点清单、代理地址
  全部来自环境变量（见 `.env.example`）。
* 未配置时该 fetcher 自动降级为"不可用"，直接返回失败，**绝不携带默认凭据运行**。
* 凭据只用于拼装 curl 参数，永不写入日志、异常信息或返回值。
"""

from __future__ import annotations

import json
import os
import subprocess
import urllib.parse
from typing import List, Optional

from ..fetcher import BaseFetcher, FetchResult, register_fetcher

TIMEOUT = 10

_ENV_API_BASE = "BLOG_FEEDS_CLASH_API_URL"
_ENV_API_SECRET = "BLOG_FEEDS_CLASH_API_SECRET"
_ENV_GROUP = "BLOG_FEEDS_CLASH_GROUP"
_ENV_NODES = "BLOG_FEEDS_CLASH_NODES"
_ENV_PROXY = "BLOG_FEEDS_HTTP_PROXY"

_current_node: Optional[str] = None


def _env(name: str) -> str:
    return os.environ.get(name, "").strip()


def node_candidates() -> List[str]:
    """从环境变量读取候选节点名（逗号分隔，保持顺序）。"""
    raw = _env(_ENV_NODES)
    return [n.strip() for n in raw.split(",") if n.strip()]


@register_fetcher("node_rotate")
class NodeRotateFetcher(BaseFetcher):
    """Fetch via the ClashX API by rotating through proxy nodes across regions."""

    @classmethod
    def is_configured(cls) -> bool:
        """是否具备运行条件。缺少任一必需配置即视为不可用。"""
        return bool(_env(_ENV_API_BASE) and _env(_ENV_API_SECRET) and node_candidates())

    def fetch(self, url: str) -> FetchResult:
        if not self.is_configured():
            # 明确降级：不尝试网络请求，也不使用任何默认凭据
            return FetchResult.fail(self.fetcher_name)

        global _current_node
        for node in node_candidates():
            if node != _current_node:
                self._switch_node(node)
            content = self._curl_fetch(url)
            if content:
                return FetchResult.ok(content, "%s:%s" % (self.fetcher_name, node))
        return FetchResult.fail(self.fetcher_name)

    def _switch_node(self, node_name: str) -> None:
        global _current_node
        group = urllib.parse.quote(_env(_ENV_GROUP) or "GLOBAL")
        base = _env(_ENV_API_BASE).rstrip("/")
        # 凭据从环境读取，只出现在子进程参数中
        secret = _env(_ENV_API_SECRET)
        cmd = [
            "curl", "-s", "-X", "PUT",
            "%s/proxies/%s" % (base, group),
            "-H", "Authorization: Bearer %s" % secret,
            "-H", "Content-Type: application/json",
            "-d", json.dumps({"name": node_name}, ensure_ascii=False),
            "--max-time", "3",
        ]
        try:
            subprocess.run(cmd, capture_output=True, timeout=5, check=False)
            _current_node = node_name
        except (OSError, subprocess.SubprocessError):
            pass

    def _curl_fetch(self, url: str) -> Optional[str]:
        # 注意：此处仍沿用 legacy 语义（不校验 HTTP 状态码），
        # 该缺陷由 P0 契约修复专项处理，不在本安全 PR 中夹带。
        cmd = ["curl", "-s"]
        proxy = _env(_ENV_PROXY)
        if proxy:
            cmd += ["-x", proxy]
        cmd += ["--tls-max", "1.2", "--max-time", str(TIMEOUT), url]
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=TIMEOUT + 5, check=False)
            if proc.returncode == 0 and len(proc.stdout or "") > 200:
                return proc.stdout
        except (OSError, subprocess.SubprocessError):
            pass
        return None
