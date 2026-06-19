#!/usr/bin/env python3
"""
BlogFeeds-Ecosystem — daily RSS feed aggregator.

Usage:
    python3 feed.py                     # Full crawl with default chain
    python3 feed.py --chain direct      # Direct fetch only
    python3 feed.py --date 2026-06-13   # Backfill a specific date
    python3 feed.py --build-raw         # Rebuild combined_raw only
    python3 feed.py --list-fetchers     # Show available fetchers
    python3 feed.py --list-sources      # Show all blog sources
"""

import sys
import os

# Ensure src/ is on path
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import src.fetchers  # register all fetchers
from src.registry import all_sources
from src.fetcher import list_fetchers
from src import core, combined, index


def main():
    args = sys.argv[1:]

    # ── Utility commands ──
    if "--list-fetchers" in args:
        print("Registered fetchers (in chain order):")
        for name, cls in list_fetchers().items():
            print(f"  {name:20s}  {cls.description()}")
        return

    if "--list-sources" in args:
        sources = all_sources()
        print(f"Total sources: {len(sources)}")
        for s in sources:
            print(f"  {s.folder:50s}  {s.rss_url}")
        return

    if "--build-raw" in args:
        today = _parse_date(args)
        combined.build(today)
        index.build(today)
        return

    # ── Full crawl ──
    today = _parse_date(args)
    chain = _parse_chain(args)

    print("╔══════════════════════════════════════════╗")
    print("║     BlogFeeds-Ecosystem  Daily Crawl     ║")
    print("╚══════════════════════════════════════════╝")
    print(f"  Date:    {today}")
    print(f"  Chain:   {' → '.join(chain) if chain else 'default'}")
    print()

    core.run(fetcher_chain=chain, today=today)


def _parse_date(args: list[str]) -> str:
    from datetime import datetime, timezone, timedelta
    for i, a in enumerate(args):
        if a == "--date" and i + 1 < len(args):
            return args[i + 1]
    beijing = timezone(timedelta(hours=8))
    return datetime.now(beijing).strftime("%Y-%m-%d")


def _parse_chain(args: list[str]):
    for i, a in enumerate(args):
        if a == "--chain" and i + 1 < len(args):
            return [n.strip() for n in args[i + 1].split(",")]
    return None


if __name__ == "__main__":
    main()
