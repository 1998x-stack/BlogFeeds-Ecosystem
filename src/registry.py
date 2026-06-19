"""
Registry: load blog sources from feeds.opml and index.md
"""

import os
import xml.etree.ElementTree as ET

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

SKIP_DIRS = {'tools', 'Daily', 'archives', '07-Future', '__pycache__', 'src'}

OPML_PATH = os.path.join(BASE_DIR, "feeds.opml")


class BlogSource:
    """A single blog feed source."""

    __slots__ = ('folder', 'title', 'rss_url', 'website')

    def __init__(self, folder: str, title: str, rss_url: str, website: str = ""):
        self.folder = folder
        self.title = title
        self.rss_url = rss_url
        self.website = website

    def __repr__(self):
        return f"<BlogSource {self.folder}>"


def load_from_opml(path: str = OPML_PATH) -> list[BlogSource]:
    """Parse OPML and return list of BlogSource."""
    sources = []
    tree = ET.parse(path)
    root = tree.getroot()
    for outline in root.iter('outline'):
        xml_url = outline.get('xmlUrl')
        text = outline.get('text', outline.get('title', ''))
        html_url = outline.get('htmlUrl', '')
        if xml_url:
            folder = _sanitize(text)
            sources.append(BlogSource(
                folder=folder,
                title=text,
                rss_url=xml_url,
                website=html_url,
            ))
    return sources


def load_from_index_md(base: str = BASE_DIR, skip_dirs: set = SKIP_DIRS) -> list[BlogSource]:
    """Scan directories, parse each index.md and return BlogSource list."""
    sources = []
    for f in sorted(os.listdir(base)):
        if not os.path.isdir(os.path.join(base, f)):
            continue
        if f.startswith('.') or f in skip_dirs:
            continue
        idx = os.path.join(base, f, "index.md")
        if not os.path.exists(idx):
            continue
        with open(idx, encoding='utf-8') as fh:
            rss_url = ""
            website = ""
            title = f
            for line in fh:
                if line.startswith('# '):
                    title = line[2:].strip()
                elif line.startswith('- **RSS URL**:'):
                    rss_url = line.split(': ', 1)[1].strip()
                elif line.startswith('- **Website**:'):
                    website = line.split(': ', 1)[1].strip()
            if rss_url:
                sources.append(BlogSource(f, title, rss_url, website))
    return sources


def _sanitize(name: str) -> str:
    """Turn a display name into a filesystem-safe folder name."""
    return name.strip().lower().replace(' ', '-').replace('/', '_')


def all_sources(base: str = BASE_DIR) -> list[BlogSource]:
    """Return all configured sources (from index.md)."""
    return load_from_index_md(base)
