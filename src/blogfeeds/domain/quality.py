"""内容等级 ``L0``–``L3`` 的判定（P2-B Task 1）。

等级回答的是**覆盖率**（coverage），不是真实性、不是可信度、也不是写作质量
--------------------------------------------------------------------------------
``L0``/``L1`` 的摘要可能是最准确的一段文字，``L3`` 抓下来的全文也可能通篇是错的；
等级只说明"这条记录手里有多少正文"。下游（检索、摘要、导出）不得把 ``L3`` 读成"已核实"，
也不得把 ``L1`` 读成"低价值"。

``L3`` 的举证责任
-----------------
只有**有真实理由相信正文基本完整**时才能给 ``L3``：

* 正文随 Feed 一起下发（``extractor`` 为 ``None`` 或 ``"feed_inline"``）—— 源头就是完整那段；
* 或提取器明确知道自己在做什么（``"trafilatura"``）且拿到的文本达到
  :data:`MIN_FULL_CONTENT_CHARS`。

**仅仅"文本很长"不构成理由**：一页导航栏、一份评论区堆叠起来可以轻松超过阈值。所以
``truncated=True``（抓取撞上 5 MiB / 长度上限）一律把上限压到 ``L2``，无论文本多长、无论
哪个提取器；不认识的提取器也一律按长度阈值保守判定，不允许自证完整。
"""

from __future__ import annotations

from enum import Enum
from typing import Optional

#: 提取器给出"全文"所需的最小正文字符数。
#: 400 的来历：低于这个长度的页面几乎一定是付费墙/摘要页/跳转页，而不是完整文章。
MIN_FULL_CONTENT_CHARS = 400

#: 视为"正文随 Feed 一起下发、无需提取"的 ``extractor`` 取值（``None`` 表示未接入提取器）
_INLINE_EXTRACTORS = frozenset({None, "feed_inline"})


class ContentQuality(str, Enum):
    """内容等级（取值是对外契约，迁移 0002 的 CHECK 与导出格式都钉住这四个值）。"""

    #: 只有标题：既没有正文也没有 Feed 摘要
    L0_TITLE_ONLY = "L0_TITLE_ONLY"
    #: 有 Feed 摘要，但没有正文
    L1_FEED_SUMMARY = "L1_FEED_SUMMARY"
    #: 有正文，但已知不完整（被截断）或来源不足以下"全文"结论
    L2_PARTIAL_CONTENT = "L2_PARTIAL_CONTENT"
    #: 有理由认为正文基本完整（见模块 docstring 的举证责任）
    L3_FULL_CONTENT = "L3_FULL_CONTENT"


def classify_quality(
    *,
    title: Optional[str],  # noqa: ARG001 - 计划钉住的签名；标题不得影响等级
    summary: Optional[str],
    content_text: Optional[str],
    truncated: bool,
    extractor: Optional[str],
) -> ContentQuality:
    """按"手里实际有什么"判定内容等级（纯函数，无 IO）。

    判定顺序（顺序即约束）：

    1. 正文为空白 -> 有摘要给 ``L1``，否则 ``L0``（**摘要不能冒充正文**）；
    2. ``truncated=True`` -> ``L2``（截断不得声称全文，哪怕文本再长）；
    3. ``extractor`` 属于"随 Feed 下发"（``None`` / ``"feed_inline"``）-> ``L3``；
    4. 其余提取器（已知 ``"trafilatura"``、未知名字亦然）：
       ``len(content_text) >= MIN_FULL_CONTENT_CHARS`` -> ``L3``，否则 ``L2``。

    Args:
        title: 标题。**不参与判定**——留着是为了让调用方显式声明"这条至少还有标题"，
            并让"标题永远不能提升等级"这件事在签名上可见。
        summary: Feed 摘要（可为 None）。
        content_text: 正文文本（可为 None；只有空白视同没有）。
        truncated: 本次正文是否被抓取上限截断。
        extractor: 产出正文的提取器；``None`` 表示正文来自 Feed 本身。

    Returns:
        对应的 :class:`ContentQuality`。
    """
    # 中文注释：先看"有没有正文"，因为没有正文时等级只能由摘要决定（摘要 ≠ 正文）。
    text = (content_text or "").strip()
    if not text:
        return (
            ContentQuality.L1_FEED_SUMMARY
            if (summary or "").strip()
            else ContentQuality.L0_TITLE_ONLY
        )

    # 中文注释：截断是"已知不完整"的硬证据，必须先于任何"看起来很长"的判断。
    if truncated:
        return ContentQuality.L2_PARTIAL_CONTENT

    if extractor in _INLINE_EXTRACTORS:
        return ContentQuality.L3_FULL_CONTENT

    return (
        ContentQuality.L3_FULL_CONTENT
        if len(text) >= MIN_FULL_CONTENT_CHARS
        else ContentQuality.L2_PARTIAL_CONTENT
    )
