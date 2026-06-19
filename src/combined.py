"""
combined_raw_{date}.md generation.
"""

import os

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SKIP_DIRS = {'tools', 'Daily', 'archives', '07-Future', '__pycache__', 'src'}


def build(today: str):
    """Merge all Daily/summary_{today}.md into combined_raw_{today}.md."""
    summaries = sorted([
        os.path.join(BASE_DIR, f, "Daily", f"summary_{today}.md")
        for f in os.listdir(BASE_DIR)
        if os.path.isdir(os.path.join(BASE_DIR, f))
        and not f.startswith('.')
        and f not in SKIP_DIRS
    ])
    summaries = [s for s in summaries if os.path.exists(s)]

    outpath = os.path.join(BASE_DIR, f"combined_raw_{today}.md")
    with open(outpath, "w", encoding="utf-8") as out:
        out.write(f"# Combined Raw Feed Summary - {today}\n\n")
        out.write(f"*Aggregated from all source feeds on {today}*\n\n")
        out.write("---\n\n")
        for s in summaries:
            with open(s, encoding="utf-8") as f:
                out.write(f.read())
            out.write("\n\n---\n\n")

    print(f"combined_raw_{today}.md generated ({len(summaries)} sources)")
