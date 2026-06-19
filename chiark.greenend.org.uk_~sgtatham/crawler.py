import feedparser
import os
from datetime import datetime

FEED_URL = "https://www.chiark.greenend.org.uk/~sgtatham/quasiblog/feed.xml"
TITLE = "chiark.greenend.org.uk/~sgtatham"

def fetch_and_save():
    print(f"Fetching {TITLE}...")
    try:
        feed = feedparser.parse(FEED_URL)
        
        daily_dir = os.path.join(os.path.dirname(__file__), "Daily")
        os.makedirs(daily_dir, exist_ok=True)
        
        date_str = datetime.now().strftime("%Y-%m-%d")
        filename = f"summary_{date_str}.md"
        filepath = os.path.join(daily_dir, filename)
        
        with open(filepath, "w", encoding="utf-8") as f:
            header = "# " + TITLE + " Daily Summary - " + date_str + "\n\n"
            f.write(header)
            
            count = 0
            for entry in feed.entries:
                if count >= 10:
                    break
                
                # Handle missing links or titles gracefully (Gotcha #10)
                link = entry.get('link', entry.get('id', '#'))
                title_text = entry.get('title', 'No Title')
                
                # Basic cleaning of title if it contains HTML tags (Gotcha #9)
                title_text = title_text.replace('<', '&lt;').replace('>', '&gt;')
                
                line = "- [" + title_text + "](" + link + ")\n"
                f.write(line)
                count += 1
                
            if count == 0:
                f.write("*No new entries found or feed is empty.*\n")
                
        print(f"Saved to {filepath} with {count} entries.")
    except Exception as e:
        print(f"Error fetching {TITLE}: {e}")

if __name__ == "__main__":
    fetch_and_save()
