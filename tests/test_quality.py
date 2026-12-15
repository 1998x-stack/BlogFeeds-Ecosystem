"""内容等级 L0–L3 的判定规则（P2-B Task 1）。

判定输入只有"这条记录实际拿到了什么"，不看来源可信度、不看作者、不看长度以外的任何信号。
用例表刻意与计划 Task 1 Step 1 的六条一一对应（默认值集中 :func:`quality_kwargs`）。
"""

from __future__ import annotations

from typing import Any, Dict

import pytest

from blogfeeds.domain.quality import ContentQuality, classify_quality


def quality_kwargs(**overrides: Any) -> Dict[str, Any]:
    """``classify_quality`` 的完整关键字参数（默认值 = "有标题、无摘要、无正文"）。"""
    kwargs: Dict[str, Any] = {
        "title": "t",
        "summary": None,
        "content_text": None,
        "truncated": False,
        "extractor": None,
    }
    kwargs.update(overrides)
    return kwargs


@pytest.mark.parametrize(
    ("kwargs", "expected"),
    [
        (quality_kwargs(), ContentQuality.L0_TITLE_ONLY),
        (quality_kwargs(summary="s"), ContentQuality.L1_FEED_SUMMARY),
        (
            quality_kwargs(summary="s", content_text="x" * 120, extractor="trafilatura"),
            ContentQuality.L2_PARTIAL_CONTENT,
        ),
        (
            quality_kwargs(summary="s", content_text="x" * 600, extractor="trafilatura"),
            ContentQuality.L2_PARTIAL_CONTENT,
        ),
        (
            quality_kwargs(
                summary="s", content_text="x" * 5000, truncated=True, extractor="trafilatura"
            ),
            ContentQuality.L2_PARTIAL_CONTENT,
        ),
        (
            quality_kwargs(summary="s", content_text="x" * 600, extractor="feed_inline"),
            ContentQuality.L3_FULL_CONTENT,
        ),
    ],
)
def test_classify_quality(kwargs: Dict[str, Any], expected: ContentQuality) -> None:
    assert classify_quality(**kwargs) == expected


def test_blank_content_is_not_content() -> None:
    """只有空白的正文等于没有正文：不得因此被抬到 L2/L3。"""
    got = classify_quality(
        **quality_kwargs(summary="s", content_text="   \n\t", extractor="trafilatura")
    )
    assert got is ContentQuality.L1_FEED_SUMMARY


def test_truncation_caps_quality_even_for_inline_feed_content() -> None:
    """截断就是截断：inline 正文再长也不能声称全文。"""
    got = classify_quality(
        **quality_kwargs(content_text="x" * 5000, truncated=True, extractor="feed_inline")
    )
    assert got is ContentQuality.L2_PARTIAL_CONTENT


def test_unknown_extractor_cannot_claim_completeness() -> None:
    """不认识的提取器不能自证完整：即使很长也不判为全文。"""
    short = classify_quality(**quality_kwargs(content_text="x" * 120, extractor="fed"))
    long = classify_quality(**quality_kwargs(content_text="x" * 600, extractor="fed"))
    assert (short, long) == (ContentQuality.L2_PARTIAL_CONTENT, ContentQuality.L2_PARTIAL_CONTENT)


def test_enum_values_are_the_contract() -> None:
    """``content_quality`` 的取值是对外契约（迁移 0002 的 CHECK 也钉住这四个值）。"""
    assert [member.value for member in ContentQuality] == [
        "L0_TITLE_ONLY",
        "L1_FEED_SUMMARY",
        "L2_PARTIAL_CONTENT",
        "L3_FULL_CONTENT",
    ]
