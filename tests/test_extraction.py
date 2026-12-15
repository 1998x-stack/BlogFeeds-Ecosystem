"""Task 5：正文提取器（``blogfeeds.processing.extract``）。

断言口径
--------
* **降级链是固定的**：每条分支都有一个真实抓取到的结果（不是 mock 出来的返回值），
  ``method`` / ``status`` / ``quality`` / ``error_reason`` 四项一起断言；
* **零网络的证明是 fixture server 的请求计数**（:meth:`AcqServer.hits`），不是"我们没调
  某个函数"——计数为 0 只能来自"真的没有发出请求";
* 所有 HTTP 都打到本进程内的 ``127.0.0.1`` fixture server，不触网、不访问真实站点。
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Iterator, List, Optional, Sequence, Tuple

import pytest

from acq_server import AcqServer
from blogfeeds.acquisition.async_http import AsyncHttpClient
from blogfeeds.domain.url_policy import UrlPolicy
from blogfeeds.processing.extract import (
    FEED_INLINE_EXTRACTOR_VERSION,
    INLINE_FULL_CONTENT_CHARS,
    METHOD_FEED_INLINE,
    METHOD_NONE,
    METHOD_TRAFILATURA,
    TRAFILATURA_EXTRACTOR_VERSION,
    ArticleExtractor,
    ExtractionRequest,
    ExtractionResult,
)
from blogfeeds.processing.html import KIND_CODE, KIND_MATH, KIND_TABLE, to_plain_text
from conftest import make_settings

#: 显式放行 fixture server 的主机（默认策略拒绝一切回环地址，见 url_policy）
FIXTURE_POLICY = UrlPolicy(allowed_hosts=["127.0.0.1"])


@pytest.fixture()
def acq() -> Iterator[AcqServer]:
    with AcqServer() as server:
        yield server


def _run(
    tmp_path: Path,
    requests: Sequence[ExtractionRequest],
    *,
    policy: Optional[UrlPolicy] = None,
    client_kwargs: Optional[dict] = None,
    extractor_kwargs: Optional[dict] = None,
) -> List[ExtractionResult]:
    """跑一轮提取：**每个用例自己建一个 session**（提取器不持有 session 生命周期）。"""
    settings = make_settings(tmp_path, BLOG_FEEDS_HTTP_TIMEOUT="5.0")

    async def go() -> List[ExtractionResult]:
        async with AsyncHttpClient(
            settings, policy or FIXTURE_POLICY, **(client_kwargs or {})
        ) as client:
            extractor = ArticleExtractor(client, **(extractor_kwargs or {}))
            return await extractor.extract(requests)

    return asyncio.run(go())


def _request(url: Optional[str], feed_content: Optional[str], **kwargs: str) -> ExtractionRequest:
    payload = {
        "article_id": "a",
        "version_id": "v",
        "url": url,
        "feed_content": feed_content,
        "title": "t",
    }
    payload.update(kwargs)
    return ExtractionRequest(**payload)  # type: ignore[arg-type]


# ─────────────────── 一、feed_inline：正文随 Feed 下发，零网络 ───────────────────


def test_inline_feed_content_avoids_network(tmp_path: Path, acq: AcqServer) -> None:
    req = ExtractionRequest(
        article_id="a",
        version_id="v",
        url=acq.url("/post/full"),
        feed_content=None,
        inline_content="x" * 1500,
        title="t",
    )
    got = (_run(tmp_path, [req]))[0]
    assert got.method == "feed_inline" and got.quality == "L3_FULL_CONTENT"
    assert got.status == "succeeded" and got.error_reason is None
    assert acq.hits() == 0  # 未发起网络请求


def test_inline_threshold_is_the_plan_value() -> None:
    """历史常量保留兼容性，但不再用长度推断全文。"""
    assert INLINE_FULL_CONTENT_CHARS == 1200


# ─────────────────── 二、trafilatura：经 AsyncHttpClient 抓页面 ───────────────────


def test_full_page_is_extracted_with_trafilatura(tmp_path: Path, acq: AcqServer) -> None:
    got = (_run(tmp_path, [_request(acq.url("/post/full"), None)]))[0]
    assert got.method == METHOD_TRAFILATURA
    assert got.status == "partial" and got.quality == "L2_PARTIAL_CONTENT"
    assert got.extractor_version == TRAFILATURA_EXTRACTOR_VERSION
    assert got.error_reason == "completeness_unverified"
    assert got.source_kind == "web_page"
    assert got.raw_sha256 is not None and len(got.raw_sha256) == 64
    assert got.content_text is not None and "完整的正文" in got.content_text
    # 样板（nav/footer）不该进正文
    assert "copyright fixture" not in got.content_text
    assert acq.hits() == 1  # 真的发了一次请求


def test_extracted_page_keeps_code_table_and_latex(tmp_path: Path, acq: AcqServer) -> None:
    got = (_run(tmp_path, [_request(acq.url("/post/rich"), None)]))[0]
    kinds = {block.kind for block in got.blocks}
    assert {KIND_CODE, KIND_TABLE} <= kinds
    plain = to_plain_text(got.blocks)
    assert "def add" in plain and "alpha" in plain
    assert r"\frac{a}{b}" in plain
    assert got.content_text == plain  # 正文与块同源


def test_short_page_without_feed_content_is_partial(tmp_path: Path, acq: AcqServer) -> None:
    """真实但很短：不能判成"两者皆无"（那会把已有正文说成没有）。"""
    got = (_run(tmp_path, [_request(acq.url("/post/short"), None)]))[0]
    assert got.status == "partial" and got.quality == "L2_PARTIAL_CONTENT"
    assert got.method == METHOD_TRAFILATURA
    assert got.error_reason == "content_too_short"
    assert got.content_text is not None


# ─────────────────── 三、降级：抓取失败 → Feed 摘要 ───────────────────


def test_http_403_degrades_to_feed_summary(tmp_path: Path, acq: AcqServer) -> None:
    req = ExtractionRequest(
        article_id="a",
        version_id="v",
        url=acq.url("/post/403"),
        feed_content="短摘要",
        title="t",
    )
    got = (_run(tmp_path, [req]))[0]
    assert got.status == "failed" and got.quality == "L1_FEED_SUMMARY"
    assert got.content_text == "短摘要"
    assert got.error_reason == "http_403"
    assert got.method == METHOD_FEED_INLINE
    assert got.extractor_version == FEED_INLINE_EXTRACTOR_VERSION


def test_short_page_degrades_to_feed_summary(tmp_path: Path, acq: AcqServer) -> None:
    got = (_run(tmp_path, [_request(acq.url("/post/short"), "订阅到的摘要比页面还完整一点")]))[0]
    assert got.status == "failed" and got.quality == "L1_FEED_SUMMARY"
    assert got.error_reason == "content_too_short"
    assert got.content_text == "订阅到的摘要比页面还完整一点"


def test_oversized_response_is_classified_not_a_crash(tmp_path: Path, acq: AcqServer) -> None:
    """撞上大小上限只是**一次可分类的失败**，不是异常。"""
    got = (
        _run(
            tmp_path,
            [_request(acq.url("/post/full"), "摘要")],
            client_kwargs={"max_bytes": 1024},
        )
    )[0]
    assert got.status == "failed" and got.quality == "L1_FEED_SUMMARY"
    assert got.error_reason == "response_too_large"
    assert got.content_text == "摘要"


def test_non_html_response_degrades(tmp_path: Path, acq: AcqServer) -> None:
    """拿到 RSS 而不是文章页：抽不出正文 -> 降级，并把原因留下。"""
    got = (_run(tmp_path, [_request(acq.url("/ok.xml"), "摘要")]))[0]
    assert got.status == "failed" and got.quality == "L1_FEED_SUMMARY"
    assert got.error_reason == "extract_empty"


def test_no_url_falls_back_to_feed_summary(tmp_path: Path) -> None:
    got = (_run(tmp_path, [_request(None, "只有摘要")]))[0]
    assert got.status == "failed" and got.quality == "L1_FEED_SUMMARY"
    assert got.error_reason == "no_url"
    assert got.content_text == "只有摘要"


# ─────────────────── 四、URL 策略：被拦的地址一个请求都不发 ───────────────────


def test_private_url_is_blocked_by_policy(tmp_path: Path, acq: AcqServer) -> None:
    req = ExtractionRequest(
        article_id="a",
        version_id="v",
        url="http://169.254.169.254/latest/meta-data",
        feed_content=None,
        title="t",
    )
    got = (_run(tmp_path, [req]))[0]
    assert got.status == "skipped" and got.quality == "L0_TITLE_ONLY"
    assert got.error_reason == "cloud_metadata_host"


def test_policy_blocked_fixture_url_issues_no_request(tmp_path: Path, acq: AcqServer) -> None:
    """一个**真实可达**的地址：被默认策略拦下，请求计数必须还是 0。"""
    req = _request(acq.url("/post/full"), None)
    got = (_run(tmp_path, [req], policy=UrlPolicy()))[0]
    assert got.status == "skipped" and got.quality == "L0_TITLE_ONLY"
    assert got.error_reason == "private_address"
    assert acq.hits() == 0


# ─────────────────── 五、两样都没有 → skipped / L0 ───────────────────


def test_skipped_when_neither_body_nor_summary(tmp_path: Path) -> None:
    got = (_run(tmp_path, [_request(None, None)]))[0]
    assert got.status == "skipped" and got.quality == "L0_TITLE_ONLY"
    assert got.method == METHOD_NONE
    assert got.content_text is None
    assert got.error_reason == "no_url"
    assert got.blocks == ()


# ─────────────────── 六、结构、中文与确定性 ───────────────────


def _rich_feed_content() -> str:
    """一段"正文随 Feed 下发"的 HTML：代码块 + 表格 + LaTeX + 足够长的正文。"""
    return (
        "<h2>技术结构</h2>"
        "<p>" + ("一段足够长的正文，用来跨过 feed_inline 的门槛。" * 60) + "</p>"
        '<pre><code class="language-python">print(1)</code></pre>'
        "<table><tr><th>key</th><th>value</th></tr><tr><td>alpha</td><td>1</td></tr></table>"
        '<p>公式 <span class="math">\\frac{a}{b}</span> 结束。</p>'
    )


def test_technical_structure_survives_end_to_end(tmp_path: Path, acq: AcqServer) -> None:
    """feed -> extract -> blocks -> plain text：代码/表格/LaTeX 一路都在。"""
    feed_content = _rich_feed_content()
    assert len(feed_content.strip()) >= INLINE_FULL_CONTENT_CHARS
    req = ExtractionRequest(
        article_id="a",
        version_id="v",
        url=acq.url("/post/full"),
        feed_content=None,
        inline_content=feed_content,
        title="t",
    )
    got = (_run(tmp_path, [req]))[0]
    assert got.method == METHOD_FEED_INLINE and got.status == "succeeded"
    code = [b for b in got.blocks if b.kind == KIND_CODE]
    assert code and code[0].language == "python" and code[0].text == "print(1)"
    assert any(b.kind == KIND_TABLE and "alpha" in b.text for b in got.blocks)
    assert any(b.kind == KIND_MATH and r"\frac{a}{b}" in b.text for b in got.blocks)
    plain = to_plain_text(got.blocks)
    for needle in ("print(1)", "alpha", r"\frac{a}{b}"):
        assert needle in plain
    assert got.content_text == plain
    assert acq.hits() == 0


def test_chinese_content_survives_without_mojibake(tmp_path: Path, acq: AcqServer) -> None:
    got = (_run(tmp_path, [_request(acq.url("/post/zh"), None)]))[0]
    assert got.content_text is not None
    assert "中文内容必须原样保留，不能变成乱码" in got.content_text
    assert "\ufffd" not in got.content_text  # 替换字符 = 解码失败


def test_extraction_is_deterministic(tmp_path: Path, acq: AcqServer) -> None:
    """同一批输入、同一份 fixture：两次运行的结果（含块）逐字段相等。"""
    requests = [_request(acq.url("/post/full"), None), _request(acq.url("/post/rich"), None)]
    first = _run(tmp_path, requests)
    second = _run(tmp_path, requests)
    assert first == second
    # 顺序与请求一一对应
    assert [r.version_id for r in first] == [r.version_id for r in requests]
    assert acq.hits() == 4  # 每条都抓了一次，没有隐藏的重试


def test_results_are_aligned_with_requests(tmp_path: Path, acq: AcqServer) -> None:
    requests: List[Tuple[str, Optional[str]]] = [
        ("v1", "x" * 1500),
        ("v2", "短摘要"),
    ]
    got = _run(
        tmp_path,
        [
            ExtractionRequest(
                article_id="a",
                version_id=vid,
                url=acq.url("/post/403"),
                feed_content=feed if vid == "v2" else None,
                inline_content=feed if vid == "v1" else None,
                title="t",
            )
            for vid, feed in requests
        ],
    )
    assert [r.version_id for r in got] == ["v1", "v2"]
    assert [r.status for r in got] == ["succeeded", "failed"]


def test_long_summary_is_not_full_content(tmp_path: Path, acq: AcqServer) -> None:
    got = _run(tmp_path, [_request(acq.url("/post/403"), "长摘要" * 1500)])[0]
    assert got.quality == "L1_FEED_SUMMARY"
    assert got.source_kind == "feed_summary"
    assert acq.hits() == 1


def test_markup_only_summary_is_title_only(tmp_path: Path) -> None:
    got = _run(tmp_path, [_request(None, "<p></p>" * 1500)])[0]
    assert got.quality == "L0_TITLE_ONLY"
    assert got.content_text is None


def test_inline_paywall_hint_is_partial(tmp_path: Path) -> None:
    req = ExtractionRequest(
        article_id="a",
        version_id="v",
        url=None,
        feed_content=None,
        title="t",
        inline_content="<p>Subscribe to continue</p>",
    )
    got = _run(tmp_path, [req])[0]
    assert got.quality == "L2_PARTIAL_CONTENT"
    assert got.source_kind == "feed_content"
