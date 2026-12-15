"""Feed 条目规范化：``FeedEntry`` -> :class:`ArticleCandidate`。

规范化规则（与需求 9 的"禁止项"一一对应）
------------------------------------------
* **不把抓取时间当发布时间**：发布时间只来自 Feed 的 ``published``/``updated``；
  无法解析就保留 ``None``。
* **统一 UTC、全程 timezone-aware**：数据库只存 UTC naive（采集层保持 aware）。
* **不无条件删除 URL 查询参数**：只去掉 fragment、规范化 scheme/host/默认端口。
  查询参数往往承载身份（``?p=123``），删掉会把不同文章合并成一条。
* **不把 RSS GUID 一律当 URL**：只有形如 http(s) 的 GUID 才作为 URL 候选。
* **不按标题合并**：标题只用于展示，从不参与身份判定。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Optional, Tuple
from urllib.parse import urlsplit, urlunsplit

from ..domain.models import FeedEntry, FeedInspection

_DEFAULT_PORTS = {"http": 80, "https": 443}

#: 视为"明显不是文章地址"的 scheme
_NON_HTTP_SCHEMES = frozenset({"mailto", "javascript", "data", "tel", "ftp"})


@dataclass(frozen=True)
class ArticleCandidate:
    """一条待入库的文章候选。

    Attributes:
        source_id: 所属信源（身份作用域）。
        external_id: 同信源内的稳定 ID（GUID/ID），可为 None。
        title: 展示标题（非空）。
        url: 规范化后的文章 URL（可为 None）。
        author: 作者。
        published_at: 发布时间（aware UTC 或 None）。
        updated_at: 更新时间（aware UTC 或 None）。
        summary: 摘要文本（可为 None）。
        discovered_at: 本次发现时间（aware UTC）。
    """

    source_id: str
    title: str
    discovered_at: datetime
    external_id: Optional[str] = None
    url: Optional[str] = None
    author: Optional[str] = None
    published_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None
    summary: Optional[str] = None
    feed_content: Optional[str] = None

    @property
    def identity_key(self) -> str:
        """用于日志/调试的粗粒度标识（真正的身份判定在持久层）。"""
        if self.external_id:
            return "external:%s" % self.external_id
        if self.url:
            return "url:%s" % self.url
        return "title-hash:%s" % _title_fingerprint(self.title)


def _title_fingerprint(title: str) -> str:
    import hashlib

    return hashlib.sha256(title.strip().lower().encode("utf-8")).hexdigest()[:12]


def canonicalize_url(url: Optional[str]) -> Optional[str]:
    """保守规范化 URL。

    * 去掉 fragment；
    * scheme/host 小写；
    * 去掉默认端口；
    * **保留** path 与全部 query（不删除查询参数）；
    * 非 http(s)、空串、无法解析 -> None。

    >>> canonicalize_url("HTTPS://Example.COM:443/post?b=2#frag")
    'https://example.com/post?b=2'
    """
    if not url:
        return None
    text = url.strip()
    if not text:
        return None
    parts = urlsplit(text)
    scheme = parts.scheme.lower()
    if scheme in _NON_HTTP_SCHEMES or scheme not in ("http", "https"):
        return None
    host = (parts.hostname or "").lower()
    if not host:
        return None
    port = parts.port
    netloc = host
    if port is not None and port != _DEFAULT_PORTS.get(scheme):
        netloc = "%s:%d" % (host, port)
    return urlunsplit((scheme, netloc, parts.path or "/", parts.query, ""))


def parse_datetime(raw: Optional[str], parsed: Optional[object] = None) -> Optional[datetime]:
    """把 Feed 时间归一为 ``aware UTC datetime``；无法确定时返回 None。

    Args:
        raw: 原始字符串（ISO-8601 / RFC-822 等常见形式）。
        parsed: feedparser 提供的 ``*_parsed``（UTC ``struct_time``），优先使用。

    Returns:
        timezone-aware UTC datetime，或 None。**绝不**用当前时间兜底。
    """
    if parsed is not None:
        try:
            import calendar

            timestamp = calendar.timegm(parsed)  # type: ignore[arg-type]
            return datetime.fromtimestamp(timestamp, tz=timezone.utc)
        except (TypeError, ValueError, OverflowError):
            pass
    if not raw:
        return None
    text = raw.strip()
    if not text:
        return None
    value = _parse_iso8601(text)
    if value is not None:
        return value
    try:
        from email.utils import parsedate_to_datetime

        value = parsedate_to_datetime(text)
    except (TypeError, ValueError, IndexError):
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _parse_iso8601(text: str) -> Optional[datetime]:
    candidate = text.strip().replace("Z", "+00:00")
    # 允许 "2026-06-19 10:00:00+08:00" 这种非严格形式
    candidate = re.sub(r"^(\d{4}-\d{2}-\d{2}) (\d{2}:\d{2})", r"\1T\2", candidate)
    try:
        value = datetime.fromisoformat(candidate)
    except ValueError:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def to_candidates(
    source_id: str,
    inspection: FeedInspection,
    discovered_at: datetime,
) -> Tuple[ArticleCandidate, ...]:
    """把一次解析结果转换为文章候选列表（顺序保持 Feed 顺序）。

    Args:
        source_id: 信源 ID。
        inspection: :func:`blogfeeds.acquisition.feedparse.inspect` 的结果。
        discovered_at: 本次发现时间（aware）。

    Returns:
        候选元组。**不在此处去重**——去重是持久层的职责（按 external_id/URL）。
    """
    if discovered_at.tzinfo is None:
        raise ValueError("discovered_at 必须是 timezone-aware")
    candidates = []
    for entry in inspection.entries:
        candidates.append(to_candidate(source_id, entry, discovered_at))
    return tuple(candidates)


def to_candidate(source_id: str, entry: FeedEntry, discovered_at: datetime) -> ArticleCandidate:
    """单条目转换（便于单测）。"""
    url = canonicalize_url(entry.link)
    external_id = (entry.external_id or "").strip() or None
    if not url and external_id:
        # 只有 URL 形态的 GUID 才作为文章地址的兜底；纯 GUID 保持 external_id 语义
        url = canonicalize_url(external_id)
    return ArticleCandidate(
        source_id=source_id,
        title=(entry.title or "No Title").strip() or "No Title",
        discovered_at=discovered_at,
        external_id=external_id,
        url=url,
        author=(entry.author or None),
        published_at=entry.published_at,
        updated_at=entry.updated_at,
        summary=entry.summary,
        feed_content=entry.feed_content,
    )
