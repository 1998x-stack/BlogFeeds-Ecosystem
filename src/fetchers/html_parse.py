"""Placeholder: HTML parser fetcher — scrape homepage for link tags."""

from ..fetcher import BaseFetcher, FetchResult, register_fetcher


@register_fetcher("html_parse")
class HTMLParseFetcher(BaseFetcher):
    """Parse site homepage HTML for RSS link tags (TODO)."""

    def fetch(self, url: str) -> FetchResult:
        # TODO: implement HTML parsing fallback
        return FetchResult.fail(self.fetcher_name)
