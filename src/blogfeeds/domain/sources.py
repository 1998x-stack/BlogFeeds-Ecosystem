"""统一信源注册表（Source Registry）。

职责
----
* **领域模型**：:class:`FeedSource`（不可变）。禁止用无约束的 dict 传递信源。
* **唯一权威配置**：``config/sources.yaml``。OPML 只作为导入/导出格式。
* **校验**：ID 唯一、URL 唯一、scheme 合法、无内嵌凭据、必填字段齐全。
* **迁移**：从 ``feeds.opml`` 与旧 ``{folder}/index.md`` 生成配置，并给出冲突审计报告。
* **身份稳定性**：``source_id`` 由**名称/目录**派生，URL 变化不改变身份。

不变量
------
1. ``source_id`` 全局唯一且格式受限（小写字母/数字/``._-``，首字符非 ``.``/``-``）。
2. ``feed_url`` 全局唯一；重复即**校验失败**（不静默去重）。
3. ``enabled=False`` 的信源不参与普通采集，但仍保留在注册表中（可追踪、可恢复）。
4. 配置加载失败一定抛 :class:`SourceConfigError`，并一次性列出全部问题。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, Iterable, Iterator, List, Mapping, Optional, Sequence, Tuple

import yaml

from .errors import ConfigError
from .url_policy import UrlPolicy, UrlPolicyError

#: 信源 ID 允许的字符（首字符不能是 ``.`` 或 ``-``）
_ID_PATTERN = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")

#: 配置 schema 版本；结构变更必须 +1 并提供迁移说明
SCHEMA_VERSION = 1

#: 默认配置文件位置（相对仓库根）
DEFAULT_CONFIG_RELPATH = Path("config") / "sources.yaml"


class SourceConfigError(ConfigError):
    """信源配置非法（一次列出全部问题）。"""

    def __init__(self, problems: Sequence[str], path: Optional[Path] = None) -> None:
        self.problems = tuple(problems)
        prefix = "信源配置非法"
        if path is not None:
            prefix += "（%s）" % path
        message = "%s：\n  - %s" % (prefix, "\n  - ".join(self.problems))
        super().__init__(message)


@dataclass(frozen=True)
class FeedSource:
    """一个 RSS/Atom 信源。

    注意：不使用 ``slots=True``——它需要 Python 3.10，而本项目的运行下限是 3.9。

    Attributes:
        source_id: 稳定身份（不由 URL 派生，URL 变更不影响）。
        name: 人类可读名称。
        feed_url: Feed 地址（http/https，公网可达）。
        website_url: 站点首页，可为 None。
        enabled: 是否参与常规采集。
        language: ISO 639-1 语言码，可为 None。
        categories: 分类标签（只读元组，保证不可变）。
        folder: 兼容字段——历史 Markdown 产物所在的目录名（可为 None）。
    """

    source_id: str
    name: str
    feed_url: str
    website_url: Optional[str] = None
    enabled: bool = True
    language: Optional[str] = None
    categories: Tuple[str, ...] = ()
    folder: Optional[str] = None

    def with_updates(self, **changes: object) -> FeedSource:
        """返回替换若干字段后的新对象（保持不可变语义）。"""
        values: Dict[str, object] = {
            "source_id": self.source_id,
            "name": self.name,
            "feed_url": self.feed_url,
            "website_url": self.website_url,
            "enabled": self.enabled,
            "language": self.language,
            "categories": self.categories,
            "folder": self.folder,
        }
        values.update(changes)
        return FeedSource(**values)  # type: ignore[arg-type]


def derive_source_id(name: str) -> str:
    """从名称/目录名派生稳定的 ``source_id``。

    规则：小写化 → 非 ``[a-z0-9._-]`` 字符替换为 ``-`` → 折叠连续 ``-``。

    >>> derive_source_id("Simon Willison")
    'simon-willison'
    >>> derive_source_id("utcc.utoronto.ca/~cks")
    'utcc.utoronto.ca-~cks'
    """
    lowered = (name or "").strip().lower()
    cleaned = re.sub(r"[^a-z0-9._-]+", "-", lowered)
    cleaned = re.sub(r"-{2,}", "-", cleaned).strip("-.")
    return cleaned or "source"


class SourceRegistry:
    """加载、校验并查询信源配置。

    Args:
        sources: 已校验的信源序列（顺序即采集顺序）。
        path: 来源配置文件（用于错误信息与审计）。
    """

    def __init__(self, sources: Sequence[FeedSource], path: Optional[Path] = None) -> None:
        self._sources: Tuple[FeedSource, ...] = tuple(sources)
        self._by_id: Dict[str, FeedSource] = {s.source_id: s for s in self._sources}
        self._by_url: Dict[str, FeedSource] = {s.feed_url: s for s in self._sources}
        self.path = path

    # ── 查询 ─────────────────────────────────────────────────
    def all(self) -> Tuple[FeedSource, ...]:
        """全部信源（含禁用的），顺序稳定。"""
        return self._sources

    def enabled(self) -> Tuple[FeedSource, ...]:
        """参与常规采集的信源。"""
        return tuple(s for s in self._sources if s.enabled)

    def get(self, source_id: str) -> FeedSource:
        """按 ID 取信源。

        Raises:
            KeyError: ID 不存在。
        """
        return self._by_id[source_id]

    def find_by_url(self, feed_url: str) -> Optional[FeedSource]:
        return self._by_url.get(feed_url)

    def __len__(self) -> int:
        return len(self._sources)

    def __iter__(self) -> Iterator[FeedSource]:
        return iter(self._sources)

    def summary(self) -> Dict[str, int]:
        """计数摘要（用于 CLI/日志）。"""
        return {
            "total": len(self._sources),
            "enabled": len(self.enabled()),
            "disabled": len(self._sources) - len(self.enabled()),
        }

    # ── 构造 ─────────────────────────────────────────────────
    @classmethod
    def load(cls, path: Path, policy: Optional[UrlPolicy] = None) -> SourceRegistry:
        """从 YAML 加载并校验。

        Raises:
            SourceConfigError: 文件缺失、YAML 非法、schema 版本不符或字段非法。
        """
        config_path = Path(path)
        if not config_path.is_file():
            raise SourceConfigError(["配置文件不存在: %s" % config_path], config_path)
        try:
            raw = yaml.safe_load(config_path.read_text(encoding="utf-8"))
        except (OSError, yaml.YAMLError) as exc:
            raise SourceConfigError(["YAML 解析失败: %s" % exc], config_path) from exc
        return cls.from_mapping(raw, path=config_path, policy=policy)

    @classmethod
    def from_mapping(
        cls,
        raw: object,
        path: Optional[Path] = None,
        policy: Optional[UrlPolicy] = None,
    ) -> SourceRegistry:
        """从已解析的映射构造（供测试与迁移使用）。"""
        problems: List[str] = []
        if not isinstance(raw, dict):
            raise SourceConfigError(["顶层必须是映射（mapping）"], path)

        version = raw.get("version", SCHEMA_VERSION)
        if version != SCHEMA_VERSION:
            problems.append("不支持的配置版本 %r（期望 %d）" % (version, SCHEMA_VERSION))

        items = raw.get("sources")
        if not isinstance(items, list) or not items:
            raise SourceConfigError(["sources 必须是非空列表"], path)

        checker = policy or UrlPolicy()
        sources: List[FeedSource] = []
        seen_ids: Dict[str, int] = {}
        seen_urls: Dict[str, str] = {}

        for index, item in enumerate(items):
            where = "sources[%d]" % index
            if not isinstance(item, dict):
                problems.append("%s 必须是映射" % where)
                continue
            source, item_problems = _parse_one(item, where, checker)
            problems.extend(item_problems)
            if source is None:
                continue
            if source.source_id in seen_ids:
                problems.append("%s: source_id 重复 %r" % (where, source.source_id))
            if source.feed_url in seen_urls:
                problems.append(
                    "%s: feed_url 重复 %r（与 %s 相同）"
                    % (where, source.feed_url, seen_urls[source.feed_url])
                )
            seen_ids[source.source_id] = index
            seen_urls[source.feed_url] = where
            sources.append(source)

        if problems:
            raise SourceConfigError(problems, path)
        return cls(sources, path=path)


def _parse_one(  # noqa: PLR0912 - 逐字段校验，分支多但逻辑线性、易核对
    item: Mapping[str, object], where: str, policy: UrlPolicy
) -> Tuple[Optional[FeedSource], List[str]]:
    """解析并校验单个信源；返回 (source, problems)。"""
    problems: List[str] = []

    name = item.get("name")
    if not isinstance(name, str) or not name.strip():
        problems.append("%s: 缺少 name" % where)
        name = ""

    source_id = item.get("id") or item.get("source_id") or ""
    if not isinstance(source_id, str) or not source_id:
        source_id = derive_source_id(name) if name else ""
    if not source_id:
        problems.append("%s: 缺少 id，且无法由 name 派生" % where)
    elif not _ID_PATTERN.match(source_id):
        problems.append(
            "%s: id %r 非法（只允许小写字母/数字/._-，首字符非 . 或 -，长度 ≤64）"
            % (where, source_id)
        )

    feed_url = item.get("feed_url") or item.get("url") or ""
    if not isinstance(feed_url, str) or not feed_url.strip():
        problems.append("%s: 缺少 feed_url" % where)
        feed_url = ""
    else:
        try:
            policy.check_static(feed_url)
        except UrlPolicyError as exc:
            problems.append("%s: feed_url 被安全策略拒绝（%s）" % (where, exc.reason))

    website_url = item.get("website_url")
    if website_url is not None:
        if not isinstance(website_url, str) or not website_url.strip():
            problems.append("%s: website_url 不能为空字符串" % where)
            website_url = None
        else:
            try:
                policy.check_static(website_url)
            except UrlPolicyError as exc:
                problems.append("%s: website_url 被安全策略拒绝（%s）" % (where, exc.reason))
                website_url = None

    enabled = item.get("enabled", True)
    if not isinstance(enabled, bool):
        problems.append("%s: enabled 必须是布尔值" % where)
        enabled = True

    language = item.get("language")
    if language is not None and not isinstance(language, str):
        problems.append("%s: language 必须是字符串" % where)
        language = None

    raw_categories = item.get("categories") or []
    if not isinstance(raw_categories, list) or not all(isinstance(c, str) for c in raw_categories):
        problems.append("%s: categories 必须是字符串列表" % where)
        raw_categories = []

    folder = item.get("folder")
    if folder is not None and (not isinstance(folder, str) or not folder.strip()):
        problems.append("%s: folder 必须是非空字符串" % where)
        folder = None

    if problems:
        return None, problems

    return (
        FeedSource(
            source_id=source_id,
            name=name.strip(),
            feed_url=feed_url.strip(),
            website_url=website_url.strip() if isinstance(website_url, str) else None,
            enabled=enabled,
            language=language,
            categories=tuple(raw_categories),
            folder=folder,
        ),
        [],
    )


# ─────────────────────────── 序列化 / 导出 ───────────────────────────


def to_mapping(sources: Iterable[FeedSource]) -> Dict[str, object]:
    """转成可 YAML 序列化的映射（字段顺序固定，便于 diff）。"""
    items: List[Dict[str, object]] = []
    for source in sources:
        entry: Dict[str, object] = {
            "id": source.source_id,
            "name": source.name,
            "feed_url": source.feed_url,
        }
        if source.website_url:
            entry["website_url"] = source.website_url
        entry["enabled"] = source.enabled
        if source.language:
            entry["language"] = source.language
        if source.categories:
            entry["categories"] = list(source.categories)
        if source.folder:
            entry["folder"] = source.folder
        items.append(entry)
    return {"version": SCHEMA_VERSION, "sources": items}


def dump_yaml(sources: Iterable[FeedSource]) -> str:
    """渲染为 YAML 文本（确定性：固定 key 顺序、不排序信源）。"""
    dumped: str = yaml.safe_dump(
        to_mapping(sources),
        allow_unicode=True,
        sort_keys=False,
        default_flow_style=False,
        width=100,
    )
    return dumped


def export_opml(sources: Iterable[FeedSource]) -> str:
    """导出为 OPML 2.0（导入/交换格式，不是运行期事实来源）。"""
    from xml.sax.saxutils import quoteattr

    lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<opml version="2.0">',
        " <head>",
        "  <title>Blog Feeds</title>",
        " </head>",
        " <body>",
        '  <outline text="Blogs" title="Blogs">',
    ]
    for source in sources:
        attrs = [
            'type="rss"',
            "text=%s" % quoteattr(source.name),
            "title=%s" % quoteattr(source.name),
            "xmlUrl=%s" % quoteattr(source.feed_url),
        ]
        if source.website_url:
            attrs.append("htmlUrl=%s" % quoteattr(source.website_url))
        lines.append("   <outline %s/>" % " ".join(attrs))
    lines += ["  </outline>", " </body>", "</opml>", ""]
    return "\n".join(lines)


# ─────────────────────────── 迁移 ───────────────────────────


@dataclass
class MigrationReport:
    """迁移审计报告：把"发现了什么、冲突在哪、做了什么"显式化。"""

    opml_count: int = 0
    index_md_count: int = 0
    merged_count: int = 0
    url_conflicts: List[str] = field(default_factory=list)
    only_in_opml: List[str] = field(default_factory=list)
    only_in_index_md: List[str] = field(default_factory=list)
    duplicate_urls: List[str] = field(default_factory=list)

    @property
    def has_conflicts(self) -> bool:
        return bool(self.url_conflicts or self.duplicate_urls)

    def as_dict(self) -> Dict[str, object]:
        return {
            "opml_count": self.opml_count,
            "index_md_count": self.index_md_count,
            "merged_count": self.merged_count,
            "url_conflicts": list(self.url_conflicts),
            "only_in_opml": list(self.only_in_opml),
            "only_in_index_md": list(self.only_in_index_md),
            "duplicate_urls": list(self.duplicate_urls),
            "has_conflicts": self.has_conflicts,
        }


def migrate_from_legacy(
    base_dir: Path,
    policy: Optional[UrlPolicy] = None,
) -> Tuple[Tuple[FeedSource, ...], MigrationReport]:
    """从历史资产（``feeds.opml`` + ``{folder}/index.md``）生成信源列表。

    资产位置解析见 :func:`blogfeeds.domain.config.legacy_sources_dir` 与
    :func:`blogfeeds.domain.config.legacy_asset_path`：P2-A 之后它们在 ``legacy/`` 下，
    迁移前布局与测试 fixture 则直接放在 ``base_dir`` 下。

    规则（显式、可审计）：
    * 以 ``index.md`` 为运行期事实来源（历史代码一直是这样读的）；
    * OPML 用于交叉校验，缺失/漂移都会写进报告，**不静默覆盖**；
    * 两侧都没有的目录不产生信源；只有 OPML 的条目也会保留（以免丢源）。

    Args:
        base_dir: 仓库根目录。
        policy: URL 策略（默认拒绝私有地址；导入阶段只做静态检查）。

    Returns:
        ``(sources, report)``。sources 顺序：先按目录名排序的 index.md 信源，
        再追加"仅存在于 OPML"的信源。
    """
    from ..acquisition import registry as legacy_registry
    from ..acquisition.registry import BlogSource
    from .config import legacy_asset_path

    base = Path(base_dir)
    report = MigrationReport()
    checker = policy or UrlPolicy()

    index_sources = legacy_registry.load_from_index_md(base)
    report.index_md_count = len(index_sources)

    opml_sources: Sequence[BlogSource] = ()
    opml_path = legacy_asset_path(base, "feeds.opml")
    if opml_path.is_file():
        opml_sources = legacy_registry.load_from_opml(opml_path)
    report.opml_count = len(opml_sources)

    opml_by_folder = {s.folder: s for s in opml_sources}
    index_folders = {s.folder for s in index_sources}

    merged: List[FeedSource] = []
    seen_urls: Dict[str, str] = {}

    for legacy in index_sources:
        opml_peer = opml_by_folder.get(legacy.folder)
        feed_url = legacy.rss_url
        if opml_peer is not None and opml_peer.rss_url != feed_url:
            report.url_conflicts.append(
                "%s: index.md=%s vs opml=%s（保留 index.md，未覆盖）"
                % (legacy.folder, feed_url, opml_peer.rss_url)
            )
        try:
            checker.check_static(feed_url)
        except UrlPolicyError as exc:
            report.url_conflicts.append(
                "%s: %s（被策略拒绝，已跳过）" % (legacy.folder, exc.reason)
            )
            continue
        if feed_url in seen_urls:
            report.duplicate_urls.append(
                "%s 与 %s 使用同一 URL" % (legacy.folder, seen_urls[feed_url])
            )
            continue
        seen_urls[feed_url] = legacy.folder
        merged.append(
            FeedSource(
                source_id=derive_source_id(legacy.folder),
                name=legacy.title or legacy.folder,
                feed_url=feed_url,
                website_url=legacy.website or (opml_peer.website if opml_peer else None),
                folder=legacy.folder,
            )
        )

    for legacy in opml_sources:
        if legacy.folder in index_folders:
            continue
        report.only_in_opml.append(legacy.folder)
        try:
            checker.check_static(legacy.rss_url)
        except UrlPolicyError as exc:
            report.url_conflicts.append(
                "%s: %s（被策略拒绝，已跳过）" % (legacy.folder, exc.reason)
            )
            continue
        if legacy.rss_url in seen_urls:
            report.duplicate_urls.append(
                "%s 与 %s 使用同一 URL（来自 opml）" % (legacy.folder, seen_urls[legacy.rss_url])
            )
            continue
        seen_urls[legacy.rss_url] = legacy.folder
        merged.append(
            FeedSource(
                source_id=derive_source_id(legacy.folder),
                name=legacy.title or legacy.folder,
                feed_url=legacy.rss_url,
                website_url=legacy.website or None,
                folder=legacy.folder,
            )
        )

    report.only_in_index_md = sorted(index_folders - set(opml_by_folder))
    report.merged_count = len(merged)
    return tuple(merged), report
