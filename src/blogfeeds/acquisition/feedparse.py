"""Feed 解析与合法性判定 —— 状态模型的唯一实现。

为什么需要独立模块
------------------
旧实现把"内容能不能用"的判断散落在每个 fetcher 里，判据是
``len(content) > 200`` 这种字节启发式：

  * 长度够了但实际是 HTML 错误页 -> 误判成功（D5/D6）
  * 语法完全合法但零条目的 Feed -> 误判失败（D7）

现在所有 fetcher 共用本模块，判据基于**解析器结论**而不是字节长度，
并且结论以 :class:`~blogfeeds.domain.models.FetchStatus` 显式表达。
"""

from __future__ import annotations

from html import escape
from typing import List, Mapping, Optional, Tuple

import feedparser

from ..domain.models import FeedEntry, FeedInspection, FetchStatus
from .normalize import parse_datetime

#: 参与状态判定的字段都来自这里，禁止在别处重复解析
_MAX_SNIFF_BYTES = 512


def inspect(content: Optional[str], max_entries: int = 10) -> FeedInspection:
    """解析内容并给出结论（不做"成功/失败"的最终裁决）。

    Args:
        content: HTTP 响应体。
        max_entries: 最多保留多少条条目（<=0 表示不限制）。

    Returns:
        :class:`FeedInspection`。``is_feed`` 表示"是否被识别为 Feed 格式"，
        ``malformed`` 表示"解析器是否报告文档损坏"。
    """
    if content is None:
        return FeedInspection(is_feed=False, malformed=False, detail="empty_body")
    text = content.strip()
    if not text:
        return FeedInspection(is_feed=False, malformed=False, detail="empty_body")

    parsed = feedparser.parse(content)
    version = str(parsed.get("version") or "")
    bozo = bool(parsed.get("bozo"))
    bozo_detail = _bozo_detail(parsed)

    entries: List[FeedEntry] = []
    for raw in parsed.entries:
        if max_entries > 0 and len(entries) >= max_entries:
            break
        link = raw.get("link") or raw.get("id") or "#"
        title = raw.get("title") or "No Title"
        entries.append(
            FeedEntry(
                title=str(title).strip(),
                link=str(link).strip(),
                external_id=_first_str(_opt(raw, "id"), _opt(raw, "guid")),
                author=_first_str(_opt(raw, "author"), _author_from_details(raw)),
                published_at=parse_datetime(_opt(raw, "published"), _opt(raw, "published_parsed")),
                updated_at=parse_datetime(_opt(raw, "updated"), _opt(raw, "updated_parsed")),
                summary=_first_str(_opt(raw, "summary"), _opt(raw, "description")),
                feed_content=_explicit_content(raw),
            )
        )

    # 判定"是不是 Feed"：解析器识别出版本号，或至少解析出了条目。
    # 仅有 HTML 错误页时两者都为空 -> NOT_A_FEED。
    is_feed = bool(version) or bool(entries)
    detail = bozo_detail or ("version=%s" % version if version else _sniff_detail(text))

    return FeedInspection(
        is_feed=is_feed,
        malformed=bozo,
        version=version,
        entries=tuple(entries),
        detail=detail,
    )


def classify(
    content: Optional[str],
    max_entries: int = 10,
    strict: bool = True,
) -> Tuple[FetchStatus, FeedInspection]:
    """把解析结论映射为显式状态。

    映射规则（回归测试锁定）::

        不是 Feed                        -> NOT_A_FEED   （失败）
        是 Feed 但解析器报损坏 + 严格模式   -> MALFORMED     （失败）
        是 Feed 但有 0 条条目             -> EMPTY         （成功）
        是 Feed 且有条目                  -> OK            （成功）

    ``strict=False`` 时，损坏但能解析出条目的 Feed 会被降级为 ``OK``
    （并在 ``inspection.malformed`` 中保留痕迹），用于容忍脏数据。
    """
    inspection = inspect(content, max_entries=max_entries)
    if not inspection.is_feed:
        return FetchStatus.NOT_A_FEED, inspection
    if inspection.malformed and strict:
        return FetchStatus.MALFORMED, inspection
    if not inspection.entries:
        return FetchStatus.EMPTY, inspection
    return FetchStatus.OK, inspection


def _explicit_content(raw: Mapping[str, object]) -> Optional[str]:
    """保留实际内联 content 字段；summary 不能作为它的兜底。"""
    items = raw.get("content")
    if not isinstance(items, (list, tuple)):
        return None
    for item in items:
        if not isinstance(item, Mapping) or item.get("src"):
            continue
        value = item.get("value")
        if not isinstance(value, str) or not value.strip():
            continue
        media_type = item.get("type")
        if media_type in ("text/html", "application/xhtml+xml"):
            return value
        if media_type == "text/plain":
            return escape(value)
    return None


def _opt(raw: Mapping[str, object], key: str) -> Optional[str]:
    """安全读取 feedparser 字段。

    必须用 ``key in raw`` 判断存在性：feedparser 对 ``updated`` 缺失有一个
    "临时映射到 published" 的兼容逻辑，会触发 ``DeprecationWarning``；
    在 ``filterwarnings=error`` 的环境里这会直接抛异常并污染解析结果。
    """
    if key not in raw:
        return None
    value = raw[key]
    return value if isinstance(value, str) else None


def _first_str(*values: object) -> Optional[str]:
    """返回第一个非空字符串（已 strip）。"""
    for value in values:
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def _author_from_details(raw: Mapping[str, object]) -> Optional[str]:
    """Atom 的 author 在 ``author_detail.name`` 里。"""
    if "author_detail" not in raw:
        return None
    detail = raw["author_detail"]
    if isinstance(detail, Mapping):
        name = detail.get("name")
        if isinstance(name, str) and name.strip():
            return name.strip()
    return None


def _bozo_detail(parsed: object) -> str:
    exc = getattr(parsed, "get", lambda _k, _d=None: None)("bozo_exception")
    if not exc:
        return ""
    return "bozo=%s" % type(exc).__name__


def _sniff_detail(text: str) -> str:
    head = text[:_MAX_SNIFF_BYTES].lstrip()
    lowered = head[:64].lower()
    if lowered.startswith("<!doctype html") or lowered.startswith("<html"):
        return "not_a_feed=html"
    if head.startswith("{") or head.startswith("["):
        return "not_a_feed=json"
    return "not_a_feed=unknown"


def status_for_http(code: int) -> Optional[FetchStatus]:
    """HTTP 状态码 -> 失败状态；2xx 返回 ``None``（表示需要继续解析判定）。"""
    if 200 <= code < 300:
        return None
    return FetchStatus.HTTP_ERROR
