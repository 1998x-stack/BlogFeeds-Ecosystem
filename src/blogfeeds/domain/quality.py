"""内容等级只描述覆盖，不描述事实真实性。无完整性证据不得仅凭长度给 L3。"""

from __future__ import annotations

from enum import Enum
from typing import Optional

# 网页提取与摘要之间的选择阈值，不是完整性的证明。
MIN_FULL_CONTENT_CHARS = 400


class ContentQuality(str, Enum):
    """稳定的数据库枚举。"""

    L0_TITLE_ONLY = "L0_TITLE_ONLY"
    L1_FEED_SUMMARY = "L1_FEED_SUMMARY"
    L2_PARTIAL_CONTENT = "L2_PARTIAL_CONTENT"
    L3_FULL_CONTENT = "L3_FULL_CONTENT"


def classify_quality(
    *,
    title: Optional[str],  # noqa: ARG001 - 标题不影响覆盖等级
    summary: Optional[str],
    content_text: Optional[str],
    truncated: bool,
    extractor: Optional[str],
) -> ContentQuality:
    """仅明确的内联正文且未发现截断，才可判为 L3。

    调用方负责区分原始 summary 与实际 content 字段。
    网页抽取器无法证明页面正文完整，默认 L2；未知提取器也只给 L2。
    """
    text = (content_text or "").strip()
    if not text:
        return (
            ContentQuality.L1_FEED_SUMMARY
            if (summary or "").strip()
            else ContentQuality.L0_TITLE_ONLY
        )
    if truncated or extractor != "feed_inline":
        return ContentQuality.L2_PARTIAL_CONTENT
    return ContentQuality.L3_FULL_CONTENT
