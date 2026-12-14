"""信源注册表：从信源目录的 ``index.md`` 与 ``feeds.opml`` 读取信源元数据。

位置
----
P2-A 起信源 Markdown 数据归档在 ``legacy/sources/{folder}/``，``feeds.opml`` 归档在
``legacy/``；迁移前布局则直接放在数据根目录下。两者的解析入口分别是
:func:`blogfeeds.domain.config.legacy_sources_dir` 与
:func:`blogfeeds.domain.config.legacy_asset_path`。

数据契约
--------
* ``index.md`` 是**磁盘上的信源元数据契约**（每个信源一个目录）：

      # {Title}
      - **RSS URL**: https://...
      - **Website**: https://...

* ``feeds.opml`` 是**导出/交换格式**，理论上与 index.md 一一对应。
  两者出现漂移时以 index.md 为准并记 WARNING：index.md 才是运行期真正读取的源。
* :data:`SKIP_DIRS` 是唯一的目录排除清单，由 index/combined 共用，禁止各自复制。
"""

from __future__ import annotations

import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from ..domain.config import legacy_asset_path, legacy_sources_dir
from ..domain.errors import SourceRegistryError
from ..runtime.logging import get_logger

logger = get_logger("registry")

#: 非信源目录（索引/合并/扫描时必须排除，唯一来源）
SKIP_DIRS = frozenset(
    {"tools", "Daily", "archives", "07-Future", "__pycache__", "src", "tests", "docs", "scripts"}
)


@dataclass(frozen=True)
class BlogSource:
    """单个信源。``folder`` 即仓库内的目录名。"""

    folder: str
    title: str
    rss_url: str
    website: str = ""


def sanitize_folder(name: str) -> str:
    """把展示名转成文件系统安全的目录名。"""
    return name.strip().lower().replace(" ", "-").replace("/", "_")


def load_from_index_md(base_dir: Path) -> List[BlogSource]:
    """扫描信源数据目录（见 :func:`blogfeeds.domain.config.legacy_sources_dir`）下的 index.md。

    Raises:
        SourceRegistryError: 目录不可读。
    """
    base = Path(base_dir)
    try:
        directory = legacy_sources_dir(base)
        entries = sorted(directory.iterdir())
    except OSError as exc:
        raise SourceRegistryError("无法读取数据根目录 %s: %s" % (base, exc)) from exc

    sources: List[BlogSource] = []
    for path in entries:
        if not path.is_dir() or path.name.startswith(".") or path.name in SKIP_DIRS:
            continue
        index_md = path / "index.md"
        if not index_md.is_file():
            continue
        title, rss_url, website = _parse_index_md(index_md, fallback_title=path.name)
        if rss_url:
            sources.append(
                BlogSource(folder=path.name, title=title, rss_url=rss_url, website=website)
            )
        else:
            logger.warning("source.missing_rss_url", extra={"folder": path.name})
    return sources


def _parse_index_md(path: Path, fallback_title: str) -> Tuple[str, str, str]:
    title, rss_url, website = fallback_title, "", ""
    try:
        with path.open(encoding="utf-8") as handle:
            for line in handle:
                if line.startswith("# ") and title == fallback_title:
                    title = line[2:].strip()
                elif line.startswith("- **RSS URL**:"):
                    rss_url = line.split(":", 1)[1].strip()
                elif line.startswith("- **Website**:"):
                    website = line.split(":", 1)[1].strip()
    except OSError as exc:
        raise SourceRegistryError("无法读取 %s: %s" % (path, exc)) from exc
    return title, rss_url, website


def load_from_opml(path: Path) -> List[BlogSource]:
    """解析 OPML 导出文件。

    Raises:
        SourceRegistryError: 文件缺失或 XML 非法。
    """
    opml = Path(path)
    if not opml.is_file():
        raise SourceRegistryError("OPML 文件不存在: %s" % opml)
    try:
        root = ET.parse(str(opml)).getroot()
    except ET.ParseError as exc:
        raise SourceRegistryError("OPML 解析失败 %s: %s" % (opml, exc)) from exc

    sources: List[BlogSource] = []
    for outline in root.iter("outline"):
        xml_url = outline.get("xmlUrl")
        if not xml_url:
            continue
        text = outline.get("text") or outline.get("title") or ""
        sources.append(
            BlogSource(
                folder=sanitize_folder(text),
                title=text,
                rss_url=xml_url,
                website=outline.get("htmlUrl", ""),
            )
        )
    return sources


def all_sources(base_dir: Optional[Path] = None) -> List[BlogSource]:
    """返回全部信源，顺序稳定（按目录名排序）。"""
    from ..domain.config import default_base_dir

    return load_from_index_md(Path(base_dir) if base_dir else default_base_dir())


def url_drift(base_dir: Optional[Path] = None) -> Dict[str, Tuple[str, str]]:
    """比较 index.md 与 feeds.opml 的 RSS URL，返回 ``{folder: (index_md_url, opml_url)}``。

    仅用于一致性审计（测试与文档）；运行时以 index.md 为准。
    """
    from ..domain.config import default_base_dir

    base = Path(base_dir) if base_dir else default_base_dir()
    opml_path = legacy_asset_path(base, "feeds.opml")
    by_opml: Dict[str, str] = {}
    if opml_path.is_file():
        for source in load_from_opml(opml_path):
            by_opml[source.folder] = source.rss_url
    drift: Dict[str, Tuple[str, str]] = {}
    for source in load_from_index_md(base):
        opml_url = by_opml.get(source.folder)
        if opml_url and opml_url != source.rss_url:
            drift[source.folder] = (source.rss_url, opml_url)
    return drift
