"""Placeholder: RSSHub fetcher — for Cloudflare-protected sites."""

from ..fetcher import BaseFetcher, FetchResult, register_fetcher


@register_fetcher("rsshub")
class RSSHubFetcher(BaseFetcher):
    """Fetch via self-hosted RSSHub instance. Covers Cloudflare sites (TODO)."""

    RSSHUB_BASE = "http://localhost:1200"  # default RSSHub port

    def fetch(self, url: str) -> FetchResult:
        # TODO: implement RSSHub routing
        # For now, just return fail — will be implemented when RSSHub is deployed
        return FetchResult.fail(self.fetcher_name)
