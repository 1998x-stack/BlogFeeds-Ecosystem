"""Task 4：安全 HTML → 结构化块（``blogfeeds.processing.html``）。

断言口径
--------
**证据是"输出里有什么"**，不是"我们调用了哪个清理函数"：脚本/样式/事件处理器必须
真的不在输出里；代码语言、表格、LaTeX、图片 ``src`` 必须真的在。全部是本进程内的字符串，
没有网络、没有真实站点。
"""

from __future__ import annotations

import pytest

from blogfeeds.processing.html import (
    KIND_CODE,
    KIND_HEADING,
    KIND_IMAGE,
    KIND_LIST,
    KIND_PARAGRAPH,
    KIND_TABLE,
    TextBlock,
    to_blocks,
    to_plain_text,
)


def test_script_and_event_handlers_are_dropped() -> None:
    html = '<p onclick="evil()">hi</p><script>alert(1)</script><iframe src="x"></iframe>'
    blocks = to_blocks(html)
    assert [b.text for b in blocks] == ["hi"]
    assert "script" not in to_plain_text(blocks).lower()


def test_code_block_language_and_table_survive() -> None:
    code = '<pre><code class="language-python">print(1)</code></pre>'
    table = "<table><tr><td>a</td></tr></table>"
    blocks = to_blocks(code + table)
    assert blocks[0].kind == "code" and blocks[0].language == "python"
    assert blocks[1].kind == "table" and "a" in blocks[1].text


def test_latex_span_preserved_verbatim() -> None:
    blocks = to_blocks(r'<span class="math">\frac{a}{b}</span><script>1</script>')
    assert any(r"\frac{a}{b}" in b.text for b in blocks)


def test_style_and_head_content_never_reach_the_blocks() -> None:
    """``style`` / ``title`` / ``meta`` 是样式与元数据，不是正文。"""
    html = (
        "<html><head><title>Never a block</title><style>p{color:red}</style>"
        '<meta name="x" content="y"></head><body><p>body text</p></body></html>'
    )
    assert [b.text for b in to_blocks(html)] == ["body text"]


def test_event_handler_attributes_never_survive() -> None:
    """属性一律不保留：``on*``、``style``、``href="javascript:"`` 都不可能出现在输出里。"""
    html = '<p onmouseover="x()" style="color:red">text</p><a href="javascript:evil()">link</a>'
    plain = to_plain_text(to_blocks(html))
    assert "text" in plain and "link" in plain
    for needle in ("onmouseover", "javascript", "color:red", "<"):
        assert needle not in plain


def test_image_keeps_only_the_src_and_is_never_loaded() -> None:
    """图片只留 ``src`` 字符串：本模块没有网络，也没有任何"去取一下"的路径。"""
    blocks = to_blocks('<p>before</p><img src="/static/cover.png" onerror="evil()" alt="x">')
    images = [b for b in blocks if b.kind == KIND_IMAGE]
    assert [b.text for b in images] == ["/static/cover.png"]


def test_heading_levels_become_heading_blocks() -> None:
    blocks = to_blocks("<h1>one</h1><p>body</p><h3>three</h3>")
    assert [(b.kind, b.text, b.level) for b in blocks] == [
        (KIND_HEADING, "one", 1),
        (KIND_PARAGRAPH, "body", None),
        (KIND_HEADING, "three", 3),
    ]


def test_list_items_are_flattened_into_one_block() -> None:
    blocks = to_blocks("<ul><li>first</li><li>second</li></ul>")
    assert len(blocks) == 1
    assert blocks[0].kind == KIND_LIST
    assert blocks[0].text == "first\nsecond"


def test_unknown_tags_keep_their_text() -> None:
    """未知标签丢标签、留文本：宁可少结构，不可丢正文。"""
    blocks = to_blocks("<custom-widget><p>kept</p></custom-widget>")
    assert [b.text for b in blocks] == ["kept"]


def test_inline_code_stays_inside_the_paragraph() -> None:
    """行内 ``code`` 不是代码块：否则一句话会被切成三块。"""
    blocks = to_blocks("<p>用 <code>str.split()</code> 分割</p>")
    assert [(b.kind, b.text) for b in blocks] == [(KIND_PARAGRAPH, "用 str.split() 分割")]


def test_trafilatura_table_markup_is_understood() -> None:
    """trafilatura 的 html 输出用 ``row``/``cell``（不是 ``tr``/``td``）。"""
    head = '<row><cell role="head">k</cell><cell>v</cell></row>'
    row = "<row><cell>a</cell><cell>1</cell></row>"
    blocks = to_blocks("<table>" + head + row + "</table>")
    assert blocks[0].kind == KIND_TABLE
    assert blocks[0].text == "k | v\na | 1"


def test_code_indentation_is_preserved_verbatim() -> None:
    """代码块只去首尾空行：缩进是代码语义的一部分。"""
    blocks = to_blocks('<pre><code class="lang-rust">fn main() {\n    run();\n}</code></pre>')
    assert blocks[0].kind == KIND_CODE
    assert blocks[0].language == "rust"
    assert blocks[0].text == "fn main() {\n    run();\n}"


def test_malformed_html_does_not_raise() -> None:
    """外部输入不可信：未闭合/错配的标签只能影响结构，不能抛异常。"""
    for html in ("<p>unclosed", "<table><tr><td>a", "<span class='math'>x", "<", "<p>a<b>b"):
        assert isinstance(to_blocks(html), list)


def test_max_chars_is_a_hard_budget() -> None:
    blocks = to_blocks("<p>" + "x" * 500 + "</p><p>second</p>", max_chars=100)
    assert sum(len(b.text) for b in blocks) == 100
    assert len(blocks) == 1


def test_max_chars_must_be_positive() -> None:
    with pytest.raises(ValueError):
        to_blocks("<p>x</p>", max_chars=0)


def test_empty_input_yields_no_blocks() -> None:
    assert to_blocks("") == []
    assert to_plain_text([]) == ""


def test_to_plain_text_joins_blocks_with_blank_lines() -> None:
    blocks = [TextBlock(kind=KIND_PARAGRAPH, text="a"), TextBlock(kind=KIND_CODE, text="b")]
    assert to_plain_text(blocks) == "a\n\nb"
