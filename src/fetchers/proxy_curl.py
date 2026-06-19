"""curl + HTTP proxy fetcher. Good fallback for GFW-blocked sites."""

import subprocess
from ..fetcher import BaseFetcher, FetchResult, register_fetcher

PROXY = "http://127.0.0.1:7890"
TIMEOUT = 15


@register_fetcher("proxy_curl")
class ProxyCurlFetcher(BaseFetcher):
    """Fetch via subprocess curl with HTTP proxy and TLS 1.2 fallback."""

    def fetch(self, url: str) -> FetchResult:
        cmd = [
            "curl", "-s", "-x", PROXY,
            "--tls-max", "1.2",       # handle legacy TLS servers
            "--max-time", str(TIMEOUT),
            url
        ]
        try:
            result = subprocess.run(cmd, capture_output=True, text=True, timeout=TIMEOUT + 5)
            if result.returncode == 0 and len(result.stdout) > 200:
                return FetchResult.ok(result.stdout, self.fetcher_name)
        except Exception:
            pass
        return FetchResult.fail(self.fetcher_name)
