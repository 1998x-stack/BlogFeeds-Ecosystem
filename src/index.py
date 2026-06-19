"""
index.json generation — blog metadata index.
"""

import os
import json

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
INDEX_PATH = os.path.join(BASE_DIR, "index.json")
SKIP_DIRS = {'tools', 'Daily', 'archives', '07-Future', '__pycache__', 'src'}


def build(today=None):
    """Scan all blog directories and build/update index.json."""
    index_data = {}
    total_entries = 0
    sources_with_data = 0

    folders = [
        f for f in os.listdir(BASE_DIR)
        if os.path.isdir(os.path.join(BASE_DIR, f))
        and not f.startswith('.')
        and f not in SKIP_DIRS
    ]

    for folder in folders:
        daily_dir = os.path.join(BASE_DIR, folder, "Daily")
        if not os.path.isdir(daily_dir):
            continue

        summaries = sorted([
            s for s in os.listdir(daily_dir)
            if s.startswith("summary_") and s.endswith(".md")
        ])

        info = {
            "name": folder,
            "total_files": len(summaries),
            "latest_date": None,
            "entries_count": 0,
        }

        if summaries:
            latest = summaries[-1]
            info["latest_date"] = latest.replace("summary_", "").replace(".md", "")

            # Count entries in latest summary
            latest_path = os.path.join(daily_dir, latest)
            try:
                with open(latest_path, encoding="utf-8") as f:
                    lines = [l for l in f if l.startswith('- [')]
                    info["entries_count"] = len(lines)
                    total_entries += len(lines)
                    if len(lines) > 0:
                        sources_with_data += 1
            except Exception:
                pass

        index_data[folder] = info

    output = {
        "metadata": {
            "generated_at": datetime.now().strftime("%Y-%m-%dT%H:%M:%S+08:00"),
            "total_blogs": len(folders),
            "sources_with_data": sources_with_data,
            "total_entries_today": total_entries,
            "description": "BlogFeeds-Ecosystem source index",
        },
        "blogs": index_data,
    }

    with open(INDEX_PATH, "w", encoding="utf-8") as f:
        json.dump(output, f, indent=2, ensure_ascii=False)

    print(f"index.json updated: {len(folders)} blogs, {total_entries} entries today")


from datetime import datetime
