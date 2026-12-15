"""安全 HTML → 结构化文本块（P2-B Task 4）。

**这里是不可信输入的边界。** 传进来的 HTML 来自任意博客、任意 CMS、任意攻击者：
本模块只做词法扫描，**不执行**任何东西——没有 JS 引擎、没有网络访问、没有文件系统、
没有图片加载。安全规则逐条对应测试：

* ``<script>`` / ``<style>`` / ``<iframe>`` **连同内容整体丢弃**（不是"剥掉标签保留文本"，
  脚本与样式里的字符串既不是正文，也不该进入检索）；
* ``<head>`` 同理：``<title>`` / ``<meta>`` 是元数据，不是正文；
* **所有属性一律不保留**：``on*`` 事件处理器、``style``、``href="javascript:"`` 都不可能
  出现在输出里——属性只有两个正当用途：``<img src>`` 与代码块的语言标记；
* ``<img>`` 只把 ``src`` 字符串存进 ``TextBlock(kind="image")``，**从不**发起加载
  （提取正文的机器不该替读者访问第三方图片，那既是隐私问题也是 SSRF 面）；
* 未知标签丢弃标签、**保留文本**：宁可少一点结构，不可丢正文。

不追求 W3C 正确，只追求"可重复 + 不丢正文 + 不引入执行面"：畸形 HTML（未闭合标签、
表格里套列表、``<pre>`` 忘了收尾）都不得抛异常——那等于让一条脏页面杀掉整轮提取。
未闭合的捕获型元素（``pre`` / 公式）会把后续文本收进同一个块：标签类型可能标错，
但文字仍然在。

块模型刻意扁平（``kind`` 是 7 个固定字符串）：段落、标题（带 ``level``）、代码（带
``language``）、表格（拍平成"行 → `` | `` 分隔的单元格"）、公式（原样保留的 LaTeX）、
列表（拍平成每项一行）、图片（只留 ``src``）。表格/列表不做语义化数据模型——需要结构化
数据请解原始 HTML，本模块只负责"技术结构在纯文本里不消失"。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, replace
from html.parser import HTMLParser
from typing import List, Optional, Sequence, Tuple

from ..runtime.logging import get_logger

logger = get_logger("html")

#: 块类型取值（对外契约：测试与下游按这些字符串分派）
KIND_PARAGRAPH = "paragraph"
KIND_HEADING = "heading"
KIND_CODE = "code"
KIND_TABLE = "table"
KIND_MATH = "math"
KIND_LIST = "list"
KIND_IMAGE = "image"

#: 空白折叠：纯文本块里换行/制表/多空格都只是"排版"，不是内容
_WHITESPACE = re.compile(r"\s+")

#: 代码块语言标记：``class="language-python"`` / ``class="lang-rust"``
#: （pandoc / Rouge / Prism 都这么写）
_LANGUAGE = re.compile(r"(?:^|\s)(?:language|lang)-([A-Za-z0-9#+_.-]+)")

#: 连内容一起丢弃的标签：可执行内容、样式、嵌入文档、元数据容器
_DROPPED_TAGS = frozenset({"script", "style", "iframe", "head"})

#: 标题标签 -> level
_HEADING_LEVELS = {"h1": 1, "h2": 2, "h3": 3, "h4": 4, "h5": 5, "h6": 6}

#: 表格结构：HTML 标准用 ``tr``/``td``/``th``；trafilatura 的 html 输出用 ``row``/``cell``
_TABLE_ROW_TAGS = frozenset({"tr", "row"})
_TABLE_CELL_TAGS = frozenset({"td", "th", "cell"})

#: 列表容器与列表项（定义列表一并拍平）
_LIST_TAGS = frozenset({"ul", "ol", "dl"})
_LIST_ITEM_TAGS = frozenset({"li", "dt", "dd"})

#: 块边界：遇到它们先把在手文本收口成段落，避免两块文字黏成一段
_BLOCK_TAGS = (
    frozenset(
        {
            "p",
            "div",
            "section",
            "article",
            "main",
            "aside",
            "header",
            "footer",
            "nav",
            "blockquote",
            "figure",
            "figcaption",
            "hr",
            "address",
            "details",
            "summary",
            "form",
            "fieldset",
        }
    )
    .union(_HEADING_LEVELS)
    .union(_LIST_TAGS)
    .union(_TABLE_ROW_TAGS)
    .union(_TABLE_CELL_TAGS)
)

#: 公式容器的 class 取值（``math`` / ``math-inline`` / ``latex``…）
_MATH_CLASS_TOKENS = frozenset({"math", "latex"})


@dataclass(frozen=True)
class TextBlock:
    """一块结构化文本（不可变）。

    Attributes:
        kind: ``paragraph`` / ``heading`` / ``code`` / ``table`` / ``math`` /
            ``list`` / ``image`` 之一。
        text: 块的内容。``kind="image"`` 时只放 ``src`` 字符串（从不加载）；
            代码与公式**原样保留**，其余块的空白已折叠。
        level: 标题层级（1–6）；非标题块为 ``None``。
        language: 代码块语言（来自 ``language-xxx`` / ``lang-xxx``）；未知为 ``None``。
    """

    kind: str
    text: str
    level: Optional[int] = None
    language: Optional[str] = None


def to_blocks(html: str, *, max_chars: int = 1_000_000) -> List[TextBlock]:
    """把一段 HTML 转成结构化文本块。

    Args:
        html: 待解析的 HTML（外部输入，不可信）。空串/``None`` 视为空输入。
        max_chars: 全部块 ``text`` 长度之和的上限（默认 1 MiB 字符）。达到上限后立即停止
            收口，最后一块按剩余预算截断——上限是硬的，不会为了凑整块而超。
            参数用于给"超大但合法的 HTML"一个确定的资源边界，不是内容判断。

    Returns:
        按文档顺序排列的块列表。没有任何文本时返回空列表。

    Raises:
        ValueError: ``max_chars`` 非正数（配置错误，必须让调用方看到）。
    """
    blocks, _ = to_blocks_with_status(html, max_chars=max_chars)
    return blocks


def to_blocks_with_status(
    html: str, *, max_chars: int = 1_000_000
) -> Tuple[List[TextBlock], bool]:
    """返回结构块和不完整标志（预算截断或解析异常）。"""
    if max_chars <= 0:
        raise ValueError("max_chars 必须为正数，收到 %r" % (max_chars,))
    parser = _BlockParser(max_chars)
    try:
        parser.feed(html or "")
        parser.close()
    except Exception as exc:
        # 中文注释：html.parser 对极端畸形输入仍可能抛异常（例如超深嵌套的字符引用）。
        # 此时返回**已经收口**的块：丢掉一条脏页面的尾部，好过丢掉整批文章。
        logger.warning(
            "html.parse_incomplete",
            extra={"error": type(exc).__name__, "blocks": len(parser.blocks)},
        )
        return parser.blocks, True
    return parser.blocks, parser.limit_reached


def to_plain_text(blocks: Sequence[TextBlock]) -> str:
    """把块列表拼成纯文本（块之间空一行）。

    刻意**不**加 Markdown 标记（围栏、列表符号、表格竖线）：``content_text`` 是纯文本，
    结构留在 :class:`TextBlock` 里，由需要结构的调用方自己渲染。图片块只贡献 ``src``。

    Args:
        blocks: :func:`to_blocks` 的输出（也可手工构造）。

    Returns:
        以 ``"\\n\\n"`` 连接的各块文本；空块被跳过。
    """
    return "\n\n".join(block.text for block in blocks if block.text)


def _squash(raw: str) -> str:
    """折叠空白并去掉首尾空白（用于段落/标题/表格/列表）。"""
    return _WHITESPACE.sub(" ", raw).strip()


def _language_of(attrs: Sequence[Tuple[str, Optional[str]]]) -> Optional[str]:
    """从 ``class`` 里取代码块语言标记。"""
    for key, value in attrs:
        if key.lower() != "class" or not value:
            continue
        match = _LANGUAGE.search(value)
        if match:
            return match.group(1)
    return None


def _is_math_element(tag: str, attrs: Sequence[Tuple[str, Optional[str]]]) -> bool:
    """判定公式容器：MathML 的 ``<math>``，或 ``class`` 里带 math/latex 的 span/div。"""
    if tag == "math":
        return True
    if tag not in {"span", "div"}:
        return False
    for key, value in attrs:
        if key.lower() != "class" or not value:
            continue
        for token in value.split():
            if token in _MATH_CLASS_TOKENS or token.startswith("math-"):
                return True
    return False


def _src_of(attrs: Sequence[Tuple[str, Optional[str]]]) -> str:
    """取 ``<img src>``（唯一被保留的属性）。"""
    for key, value in attrs:
        if key.lower() == "src":
            return (value or "").strip()
    return ""


class _BlockParser(HTMLParser):
    """边扫边收口的状态机。

    只在"块的边界"（段落/标题/代码/表格/列表的起止）把缓冲落成 :class:`TextBlock`，
    其余位置一律往当前缓冲追加文本——这样行内标签（``<b>`` / ``<a>`` / ``<span>``）
    既不产生噪声块，也不会被丢掉。

    Args:
        max_chars: 块文本总预算（见 :func:`to_blocks`）。
    """

    def __init__(self, max_chars: int) -> None:
        super().__init__(convert_charrefs=True)
        self._max_chars = max_chars
        self._blocks: List[TextBlock] = []
        self._total = 0
        self._limit_reached = False

        #: ``script`` / ``style`` / ``iframe`` / ``head`` 的嵌套深度（>0 时一切文本丢弃）
        self._suppress_depth = 0

        #: 当前段落缓冲
        self._text_parts: List[str] = []

        #: 代码块：深度（``pre`` 里还会套 ``code``）、语言、原样缓冲
        self._code_depth = 0
        self._code_language: Optional[str] = None
        self._code_parts: List[str] = []

        #: 公式块：起止标签栈、原样缓冲
        self._math_tags: List[str] = []
        self._math_parts: List[str] = []

        #: 表格块：深度、行（每行是已收口的单元格文本）、当前单元格缓冲
        self._table_depth = 0
        self._table_rows: List[List[str]] = []
        self._cell_parts: List[str] = []

        #: 列表块：深度、已收口的条目、当前条目缓冲
        self._list_depth = 0
        self._list_items: List[str] = []
        self._item_parts: List[str] = []

        #: 标题：层级与缓冲（``None`` 表示不在标题里）
        self._heading_level: Optional[int] = None
        self._heading_parts: List[str] = []

    @property
    def blocks(self) -> List[TextBlock]:
        """已收口的块（解析中断时也有效）。"""
        return self._blocks

    @property
    def limit_reached(self) -> bool:
        """是否因预算被截断。"""
        return self._limit_reached

    # ── HTMLParser 回调 ──────────────────────────────────────
    def handle_starttag(self, tag: str, attrs: List[Tuple[str, Optional[str]]]) -> None:
        tag = tag.lower()
        if self._limit_reached:
            return
        if self._enter_dropped(tag):
            return
        if self._start_capture(tag, attrs):
            return
        self._start_block(tag, attrs)

    def handle_startendtag(self, tag: str, attrs: List[Tuple[str, Optional[str]]]) -> None:
        # 自闭合写法（``<img/>`` / ``<br/>``）：只有 img 有输出，其余等价于一个块边界
        self.handle_starttag(tag, attrs)
        self.handle_endtag(tag)

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if self._leave_dropped(tag):
            return
        if self._limit_reached:
            return
        if self._end_capture(tag):
            return
        self._end_block(tag)

    def handle_data(self, data: str) -> None:
        self._append_text(data)

    # ── 标签分派（拆成小节，避免一条巨型 if/elif）──────────────
    def _enter_dropped(self, tag: str) -> bool:
        """处理丢弃型标签；返回 True 表示本次开始标签已处理完。"""
        if self._suppress_depth:
            if tag in _DROPPED_TAGS:
                self._suppress_depth += 1
            return True
        if tag in _DROPPED_TAGS:
            self._suppress_depth += 1
            return True
        return False

    def _leave_dropped(self, tag: str) -> bool:
        """处理丢弃型标签的结束；返回 True 表示本次结束标签已处理完。"""
        if not self._suppress_depth:
            return False
        if tag in _DROPPED_TAGS:
            self._suppress_depth -= 1
        return True

    def _start_capture(self, tag: str, attrs: Sequence[Tuple[str, Optional[str]]]) -> bool:
        """处理代码/公式/表格等"原样捕获"型开始标签。"""
        if tag == "pre":
            self._start_code(attrs)
            return True
        if tag == "code":
            # 行内 `code` 是段落的一部分；只有"带语言标记"或"在 pre 里"才是代码块
            if self._code_depth or _language_of(attrs):
                self._start_code(attrs)
            return True
        if _is_math_element(tag, attrs):
            self._flush_text()
            self._math_tags.append(tag)
            return True
        if self._table_depth:
            self._start_table_child(tag)
            return True
        if tag == "table":
            self._flush_text()
            self._table_rows = []
            self._table_depth = 1
            return True
        return False

    def _start_block(self, tag: str, attrs: Sequence[Tuple[str, Optional[str]]]) -> None:
        """处理块边界与行内特殊标签。"""
        if tag in _HEADING_LEVELS:
            self._finish_heading()
            self._heading_level = _HEADING_LEVELS[tag]
            self._heading_parts = []
        elif tag in _LIST_TAGS:
            self._flush_text()
            if self._list_depth == 0:
                self._list_items = []
            self._list_depth += 1
        elif self._list_depth and tag in _LIST_ITEM_TAGS:
            self._finish_list_item()
        elif tag == "br":
            # ``<br>`` 是硬换行，不是段落边界：句子里断行不能把一句话拆成两块
            self._append_text(" ")
        elif tag == "img":
            src = _src_of(attrs)
            self._flush_text()
            if src:
                self._emit(TextBlock(kind=KIND_IMAGE, text=src))
        elif tag in _BLOCK_TAGS and not self._code_depth:
            # 代码块里的块级标签（高亮器会输出 ``<div class="line">``）不打断代码
            self._flush_text()

    def _end_capture(self, tag: str) -> bool:
        """处理代码/公式/表格等捕获型结束标签。"""
        if tag in {"pre", "code"} and self._code_depth:
            self._code_depth -= 1
            if self._code_depth == 0:
                self._finish_code()
            return True
        if self._math_tags and tag == self._math_tags[-1]:
            self._math_tags.pop()
            if not self._math_tags:
                self._finish_math()
            return True
        if tag == "table" and self._table_depth:
            self._finish_table()
            return True
        if (tag in _TABLE_ROW_TAGS or tag in _TABLE_CELL_TAGS) and self._table_depth:
            self._finish_cell()
            return True
        return False

    def _end_block(self, tag: str) -> None:
        """处理块边界与标题/列表的结束。"""
        if tag in _HEADING_LEVELS and self._heading_level is not None:
            self._finish_heading()
        elif tag in _LIST_ITEM_TAGS and self._list_depth:
            self._finish_list_item()
        elif tag in _LIST_TAGS and self._list_depth:
            self._finish_list_item()
            self._list_depth -= 1
            if self._list_depth == 0:
                self._finish_list()
        elif tag in _BLOCK_TAGS and not self._code_depth:
            self._flush_text()

    def _append_text(self, data: str) -> None:
        """把文本送进**当前**捕获器（路由顺序即嵌套优先级）。"""
        if self._limit_reached or self._suppress_depth or not data:
            return
        # 中文注释：路由顺序即嵌套优先级——最深且最"原样"的捕获器先拿文本。
        if self._math_tags:
            self._math_parts.append(data)
        elif self._code_depth:
            self._code_parts.append(data)
        elif self._table_depth:
            self._cell_parts.append(data)
        elif self._list_depth:
            self._item_parts.append(data)
        elif self._heading_level is not None:
            self._heading_parts.append(data)
        else:
            self._text_parts.append(data)

    def close(self) -> None:
        super().close()
        if self._limit_reached:
            return
        # 中文注释：EOF 时把每个还开着的捕获器收口（未闭合标签只影响块类型，不丢文字）
        self._finish_heading()
        self._finish_list_item()
        self._finish_list()
        self._finish_table()
        self._finish_math()
        self._finish_code()
        self._flush_text()

    # ── 捕获器 ──────────────────────────────────────────────
    def _start_code(self, attrs: Sequence[Tuple[str, Optional[str]]]) -> None:
        if self._code_depth == 0:
            self._flush_text()
            self._code_parts = []
            self._code_language = _language_of(attrs)
        elif self._code_language is None:
            # ``<pre><code class="language-python">``：语言标记写在内层
            self._code_language = _language_of(attrs)
        self._code_depth += 1

    def _finish_code(self) -> None:
        text = "".join(self._code_parts)
        language = self._code_language
        self._code_parts = []
        self._code_language = None
        # 中文注释：代码块只去首尾空行——缩进是代码语义的一部分，不参与空白折叠
        cleaned = text.strip("\n").rstrip()
        if cleaned.strip():
            self._emit(TextBlock(kind=KIND_CODE, text=cleaned, language=language))

    def _finish_math(self) -> None:
        text = "".join(self._math_parts).strip()
        self._math_parts = []
        if text:
            # 中文注释：公式原样保留（LaTeX 的空白与换行不折叠），下游才能重排渲染
            self._emit(TextBlock(kind=KIND_MATH, text=text))

    def _start_table_child(self, tag: str) -> None:
        if tag in _TABLE_ROW_TAGS:
            self._finish_cell()
            self._table_rows.append([])
        elif tag in _TABLE_CELL_TAGS:
            self._finish_cell()

    def _finish_cell(self) -> None:
        text = _squash("".join(self._cell_parts))
        self._cell_parts = []
        if not text:
            return
        if not self._table_rows:
            self._table_rows.append([])
        self._table_rows[-1].append(text)

    def _finish_table(self) -> None:
        self._finish_cell()
        rows = [" | ".join(cells) for cells in self._table_rows if cells]
        self._table_rows = []
        self._table_depth = 0
        if rows:
            self._emit(TextBlock(kind=KIND_TABLE, text="\n".join(rows)))

    def _finish_list_item(self) -> None:
        text = _squash("".join(self._item_parts))
        self._item_parts = []
        if text:
            self._list_items.append(text)

    def _finish_list(self) -> None:
        self._finish_list_item()
        items = self._list_items
        self._list_items = []
        self._list_depth = 0
        if items:
            self._emit(TextBlock(kind=KIND_LIST, text="\n".join(items)))

    def _finish_heading(self) -> None:
        level = self._heading_level
        text = _squash("".join(self._heading_parts))
        self._heading_parts = []
        self._heading_level = None
        if level is not None and text:
            self._emit(TextBlock(kind=KIND_HEADING, text=text, level=level))

    def _flush_text(self) -> None:
        text = _squash("".join(self._text_parts))
        self._text_parts = []
        if text:
            self._emit(TextBlock(kind=KIND_PARAGRAPH, text=text))

    def _emit(self, block: TextBlock) -> None:
        """收口一块文本，并执行 ``max_chars`` 硬预算。"""
        if self._limit_reached or not block.text:
            return
        remaining = self._max_chars - self._total
        if remaining <= 0:
            self._limit_reached = True
            return
        if len(block.text) > remaining:
            block = replace(block, text=block.text[:remaining])
            self._limit_reached = True
        self._blocks.append(block)
        self._total += len(block.text)
