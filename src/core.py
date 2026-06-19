"""
Core orchestration: chain fetchers, save summaries, build combined output.
"""

import os
from typing import Optional
import feedparser
from datetime import datetime, timezone, timedelta

from .registry import all_sources
from .fetcher import list_fetchers, FetchResult
from . import combined as combined_mod

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BEIJING_TZ = timezone(timedelta(hours=8))
TODAY = datetime.now(BEIJING_TZ).strftime("%Y-%m-%d")


from typing import Optional

def run(fetcher_chain: Optional[list[str]] = None, today: str = TODAY, rebuild_index: bool = True):
    """
    Run the full pipeline:
      1. Load all sources
      2. For each source, try fetchers in priority order
      3. Save summary_{today}.md to each blog's Daily/ directory
      4. Build combined_raw_{today}.md
      5. Update index.json

    Args:
        fetcher_chain: Ordered list of fetcher names (e.g. ["direct", "proxy_curl", "node_rotate"])
                       Default: all registered fetchers in registration order
        today: Date string YYYY-MM-DD
        rebuild_index: Whether to regenerate index.json after crawl
    """
    if fetcher_chain is None:
        fetcher_chain = list(list_fetchers().keys())

    sources = all_sources()
    total = len(sources)
    print(f"Sources: {total}")
    print(f"Fetcher chain: {' → '.join(fetcher_chain)}")
    print()

    chain = _build_chain(fetcher_chain)

    success = 0
    failed = []

    for i, source in enumerate(sources, 1):
        result: FetchResult = FetchResult.fail()
        for fetcher in chain:
            result = fetcher.fetch(source.rss_url)
            if result.success:
                break

        entries = _save_summary(source.folder, result.content)
        if entries > 0:
            success += 1
            status = f"OK ({entries} entries via {result.fetcher})"
        else:
            failed.append(source.folder)
            status = f"FAIL (tried: {', '.join(f.fetcher_name for f in chain)})"

        print(f"  [{i}/{total}] {source.folder} ... {status}")

    print(f"\n=== Done: {success}/{total} feeds saved ===")

    # Build combined raw
    combined_mod.build(today)

    # Rebuild index
    if rebuild_index:
        try:
            from . import index as index_mod
            index_mod.build(today)
        except ImportError:
            pass

    # Summary
    if failed:
        print(f"\nFailed ({len(failed)}):")
        for name in failed:
            print(f"  - {name}")

    return success, failed


def _build_chain(names: list[str]):
    """Instantiate fetchers from names."""
    registry = list_fetchers()
    instances = []
    for name in names:
        cls = registry.get(name)
        if cls is None:
            print(f"  [WARN] Unknown fetcher '{name}', skipping")
            continue
        instances.append(cls())
    return instances


def _save_summary(folder: str, content: Optional[str], today: str = TODAY) -> int:
    """Parse RSS XML and write summary_{today}.md. Returns entry count."""
    if not content or len(content) < 200:
        return 0
    feed = feedparser.parse(content)
    if not feed.entries:
        return 0

    daily_dir = os.path.join(BASE_DIR, folder, "Daily")
    os.makedirs(daily_dir, exist_ok=True)
    filepath = os.path.join(daily_dir, f"summary_{today}.md")
    title = folder.replace("_", " ").title()

    with open(filepath, "w", encoding="utf-8") as f:
        f.write(f"# {title} Daily Summary - {today}\n\n")
        for i, entry in enumerate(feed.entries):
            if i >= 10:
                break
            link = entry.get('link', entry.get('id', '#'))
            etitle = entry.get('title', 'No Title')
            f.write(f"- [{etitle}]({link})\n")
        if not feed.entries:
            f.write("*No new entries found.*\n")

    return min(len(feed.entries), 10)
