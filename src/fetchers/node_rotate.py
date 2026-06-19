"""ClashX multi-node rotation fetcher.

Uses ClashX REST API to switch proxy nodes across regions,
then retries via curl + proxy. This overcomes per-node IP blocking.
"""

import json
import subprocess
import urllib.parse
from ..fetcher import BaseFetcher, FetchResult, register_fetcher

API_BASE = "http://127.0.0.1:49496"
API_SECRET = "bMn-6Hz-uZY-4wg"
GROUP_ENCODED = urllib.parse.quote("🏆 比特云")
PROXY = "http://127.0.0.1:7890"
TIMEOUT = 10

# Prioritised node list — different regions for maximum coverage
NODE_CANDIDATES = [
    "🇸🇬 新加坡 01",
    "🇸🇬 新加坡 04",
    "🇯🇵 日本 03",
    "🇯🇵 专线日本 01 倍率3",
    "🇺🇸 美国 02",
    "🇺🇸 专线美国 01 倍率3",
    "🇹🇼 台湾 01",
    "🇭🇰 香港 05",
    "🇭🇰 专线香港 01 倍率3",
    "🇰🇷 韩国 02",
]

_current_node = None


@register_fetcher("node_rotate")
class NodeRotateFetcher(BaseFetcher):
    """Fetch via ClashX API by rotating through proxy nodes across regions."""

    def fetch(self, url: str) -> FetchResult:
        global _current_node
        for node in NODE_CANDIDATES:
            if node != _current_node:
                self._switch_node(node)
            content = self._curl_fetch(url)
            if content:
                return FetchResult.ok(content, f"{self.fetcher_name}:{node}")
        return FetchResult.fail(self.fetcher_name)

    def _switch_node(self, node_name: str):
        global _current_node
        cmd = [
            "curl", "-s", "-X", "PUT",
            f"{API_BASE}/proxies/{GROUP_ENCODED}",
            "-H", f"Authorization: Bearer {API_SECRET}",
            "-H", "Content-Type: application/json",
            "-d", json.dumps({"name": node_name}),
            "--max-time", "3"
        ]
        try:
            subprocess.run(cmd, capture_output=True, timeout=5)
            _current_node = node_name
        except Exception:
            pass

    def _curl_fetch(self, url: str):
        cmd = ["curl", "-s", "-x", PROXY, "--tls-max", "1.2", "--max-time", str(TIMEOUT), url]
        try:
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=TIMEOUT + 5)
            if r.returncode == 0 and len(r.stdout) > 200:
                return r.stdout
        except Exception:
            pass
        return None
