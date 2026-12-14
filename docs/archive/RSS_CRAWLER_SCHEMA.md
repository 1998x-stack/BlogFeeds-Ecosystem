> **Historical only** — 不再作为当前实现规格。
> Original date: 2026-06-19。
> Superseded by: [`docs/ARCHITECTURE.md`](../ARCHITECTURE.md) 与 [`docs/DATA_MODEL.md`](../DATA_MODEL.md)（每个信源一个 `crawler.py` 的形态已在 P2-A 删除）。

# RSS Crawler System Schema & Progress

## 1. Project Structure
Each blog source is organized into its own directory under `BlogFeeds-Ecosystem/`.
Directory Name: `[sanitized_domain]` (e.g., `gilesthomas.com`)

### Directory Contents:
- **`index.md`**: Metadata about the feed.
  ```markdown
  # [Title]
  - **RSS URL**: [xmlUrl from OPML]
  - **Website**: [htmlUrl from OPML]
  ```
- **`crawler.py`**: The execution script for this specific feed.
  ```python
  import feedparser
  import os
  from datetime import datetime

  FEED_URL = "[xmlUrl]"
  TITLE = "[Title]"

  def fetch_and_save():
      print(f"Fetching {TITLE}...")
      feed = feedparser.parse(FEED_URL)
      
      daily_dir = os.path.join(os.path.dirname(__file__), "Daily")
      os.makedirs(daily_dir, exist_ok=True)
      
      date_str = datetime.now().strftime("%Y-%m-%d")
      filename = f"summary_{date_str}.md"
      filepath = os.path.join(daily_dir, filename)
      
      with open(filepath, "w") as f:
          f.write(f"# {TITLE} Daily Summary - {date_str}\n\n")
          for entry in feed.entries[:10]:
              f.write(f"- [{entry.title}]({entry.link})\n")
              
      print(f"Saved to {filepath}")

  if __name__ == "__main__":
      fetch_and_save()
  ```
- **`Daily/`**: Stores daily summary files.
  - Filename format: `summary_YYYY-MM-DD.md`
  - Content format: Markdown list of top 10 recent entries.

## 2. Execution Status (2026-05-10)
Total Feeds: 92
Executed: 92
Remaining: 0

### Executed Batches:
1. **Batch 1 (3)**: gilesthomas.com, garymarcus.substack.com, michael.stapelberg.ch
2. **Batch 2 (5)**: danielchasehooper.com, micahflee.com, matklad.github.io, borretti.me, simonwillison.net
3. **Batch 3 (10)**: eli.thegreenplace.net, downtowndougbrown.com, buttondown.com_hillelwayne, fabiensanglard.net, xeiaso.net, terriblesoftware.org, experimental-history.com, entropicthoughts.com, righto.com, philiplaine.com
4. **Batch 4 (10)**: matduggan.com, construction-physics.com, lcamtuf.substack.com, blog.jim-nielsen.com, brutecat.com, oldvcr.blogspot.com, rachelbythebay.com, gwern.net, timsh.org, computer.rip
5. **Batch 5 (10)**: filfre.net, ericmigi.com, evanhahn.com, shkspr.mobi, rakhim.exotext.com, overreacted.io, abortretry.fail, daringfireball.net, refactoringenglish.com, paulgraham.com
6. **Batch 6 (20)**: danielwirtz.com, xania.org, skyfall.dev, hey.paris, antirez.com, troyhunt.com, tedium.co, jayd.ml, chadnauseam.com, anildash.com, hugotunius.se, johndcook.com, maurycyz.com, beej.us, idiallo.com, derekthompson.org, bogdanthegeek.github.io, pluralistic.net, minimaxir.com, it-notes.dragas.net
7. **Batch 7 (34 - Final)**: All remaining sources including `bernsteinbear.com` (failed due to missing link attribute), `herman.bearblog.dev`, `miguelgrinberg.com`, `krebsonsecurity.com`, etc.

## 3. Observations & Quality
- **Format Consistency**: All crawlers produce a uniform Markdown summary.
- **Content Variety**: Successfully captures diverse content types (technical deep-dives, security research, retro computing, social commentary).
- **Edge Cases**: 
  - `rachelbythebay.com`: Feed was empty or failed to parse on this run (produced empty summary).
  - `gwern.net`: RSS feed points to Substack newsletters which may be dated (2020-2021), not reflecting real-time updates.
