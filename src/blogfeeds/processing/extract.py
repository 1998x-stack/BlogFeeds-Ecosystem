"""正文提取（P2-B Task 5）：feed_inline > trafilatura > 确定性降级。

降级链（顺序固定；改它就是改契约）
----------------------------------
1. ``feed_content`` 去空白后 ≥ :data:`INLINE_FULL_CONTENT_CHARS`（1200）→ 正文已经随 Feed
   下发，``method="feed_inline"``、``status="succeeded"``，**一个请求都不发**；
2. 否则若有 ``url``：**经** :class:`AsyncHttpClient` 抓一次，再用 trafilatura 抽正文；
   抽出的纯文本 ≥ ``min_full_chars``（默认 :data:`MIN_FULL_CONTENT_CHARS` = 400）→
   ``method="trafilatura"``、``status="succeeded"``；
3. 抓取失败 / 非 200 / 抽不出正文 / 正文过短 → 有 ``feed_content`` 就降级成 Feed 摘要：
   ``status="failed"``，``error_reason`` 记录分类，正文位置放摘要原文，等级 ``L1``；
4. 连摘要也没有 → ``status="skipped"``、``quality="L0_TITLE_ONLY"``，不产出任何正文。

**提取器从不自己发 HTTP。** 抓取一律走 ``AsyncHttpClient``：G36 的地址钉住、逐跳 URL 策略、
解压后大小上限、超时、代理拒绝（G38）全都只在那一层成立；在这里另开一条 aiohttp 路径等于
把它们全部作废。同理**不用** trafilatura 自带的下载器（``trafilatura.downloads``）——它会
绕过 URL 策略直接连目标，所以 ``tests/acq_server.py`` 的请求计数才有意义。

等级（``quality``）来自 :func:`classify_quality`，不由长度自己拍
--------------------------------------------------------------
* ``feed_inline`` 的正文随 Feed 下发 → ``L3``；
* ``trafilatura`` 的正文按 400 字阈值 → ``L3`` / ``L2``；
* **降级到摘要时按"没有正文、只有摘要"送进 classify_quality**（``content_text=None``，
  摘要放 ``summary``）：摘要是摘要、不是正文，再长也不能判成 ``L3``——这正是
  ``quality`` 模块写下的举证责任；
* 两者皆无 → ``L0``。

``status`` 由等级派生（``L3→succeeded`` / ``L2→partial`` / ``L1→failed`` /
``L0→skipped``），两者永远一致：不会出现"等级说没有正文、状态却说成功"的记录。

``blocks`` 是 Task 4 的结构化结果，``content_text == to_plain_text(blocks)``（有正文时）：
技术结构（代码/表格/公式）留在块里，入库与检索用纯文本，两者同源、不会各说各话。
"""

from __future__ import annotations

import warnings
from dataclasses import dataclass
from typing import List, Optional, Sequence, Tuple

from ..acquisition.async_http import AsyncHttpClient, HttpResponse
from ..domain.quality import MIN_FULL_CONTENT_CHARS, ContentQuality, classify_quality
from ..runtime.logging import get_logger
from .html import TextBlock, to_blocks, to_plain_text

with warnings.catch_warnings():
    # 中文注释：trafilatura -> courlan -> urllib3.contrib.socks 在 import 时对"未装 PySocks"
    # 发 DependencyWarning。入库路径是 DIRECT only（G38），本项目从不使用 SOCKS 代理，
    # 这条警告是噪声；而全局 warnings 策略是"警告即错误"（见 pyproject filterwarnings），
    # 所以只在这一次 import 的范围内忽略，不改变其它任何地方的严格性。
    warnings.simplefilter("ignore")
    import trafilatura

logger = get_logger("extract")

#: ``feed_content`` 达到这个长度就认为"正文随 Feed 完整下发"（计划钉住的 1200）。
#: 与 :data:`MIN_FULL_CONTENT_CHARS`（400）是两回事：400 判的是"抓回来的页面是不是完整文章"，
#: 1200 判的是"这条 Feed 是不是直接把全文塞给我们了"——后者的门槛要高得多，
#: 因为把一段 500 字的摘要当成全文写库，比多抓一次页面要糟得多。
INLINE_FULL_CONTENT_CHARS = 1200

#: 提取方法取值（写入 ``article_versions.extraction_method``）
METHOD_FEED_INLINE = "feed_inline"
METHOD_TRAFILATURA = "trafilatura"
METHOD_NONE = "none"

#: 正文来自 Feed 时的提取器版本串（``feed_inline@1``：本模块的块解析规则版本）
FEED_INLINE_EXTRACTOR_VERSION = "feed_inline@1"
#: 未产出正文时的版本串（attempt 表的 ``extractor_version`` 是 NOT NULL）
NO_EXTRACTOR_VERSION = "none@1"
#: 实际使用的 trafilatura 版本 —— 记进库，才有可能解释"同一页两年前后抽出的正文不同"
TRAFILATURA_EXTRACTOR_VERSION = "trafilatura@%s" % getattr(trafilatura, "__version__", "unknown")

#: 等级 -> 状态（见模块 docstring：两者由同一次判定派生，不会互相矛盾）
_STATUS_BY_QUALITY = {
    ContentQuality.L3_FULL_CONTENT: "succeeded",
    ContentQuality.L2_PARTIAL_CONTENT: "partial",
    ContentQuality.L1_FEED_SUMMARY: "failed",
    ContentQuality.L0_TITLE_ONLY: "skipped",
}


@dataclass(frozen=True)
class ExtractionRequest:
    """一次提取请求（一条不可变版本）。

    Attributes:
        article_id: 文章 id（仅用于日志与审计关联，提取本身只看 ``version_id``）。
        version_id: 版本 id（结果按它回填）。
        url: 文章 URL；``None`` 表示没有可抓的地址（只剩 Feed 内容可用）。
        feed_content: ``content:encoded`` 或 ``summary`` 的原始 HTML/文本；``None`` 表示没有。
        title: 标题（传给 :func:`classify_quality`；标题永远不提升等级）。
    """

    article_id: str
    version_id: str
    url: Optional[str]
    feed_content: Optional[str]
    title: Optional[str]


@dataclass(frozen=True)
class ExtractionResult:
    """一次提取的结论（``None`` ≠ ``""``：前者是"没有"，后者是"有但是空"）。

    Attributes:
        version_id: 对应的版本 id。
        content_text: 可检索的纯文本；降级时是 Feed 摘要原文；``skipped`` 时为 ``None``。
        quality: :class:`ContentQuality` 的取值（``L0``–``L3``）。
        method: ``feed_inline`` / ``trafilatura`` / ``none``。
        extractor_version: 产出正文的提取器版本串（如 ``trafilatura@2.0.0``）。
        status: ``succeeded`` / ``partial`` / ``failed`` / ``skipped``（由等级派生）。
        error_reason: 失败/跳过的机器可读原因（``http_403``、``timeout``、``private_address``…）。
        blocks: 结构化块（:mod:`blogfeeds.processing.html`）；没有正文时为空元组。
    """

    version_id: str
    content_text: Optional[str]
    quality: str
    method: str
    extractor_version: str
    status: str
    error_reason: Optional[str] = None
    blocks: Tuple[TextBlock, ...] = ()
    source_kind: str = "unknown"
    raw_sha256: Optional[str] = None


class ArticleExtractor:
    """按固定降级链抽取正文的提取器。

    Args:
        client: 已进入上下文的 :class:`AsyncHttpClient`。提取器**不**创建 session
            （一次运行只允许一个 session，生命周期归调用方），也**不**自己发请求。
        min_full_chars: trafilatura 正文被判成"完整"的最小字符数；默认沿用
            :data:`MIN_FULL_CONTENT_CHARS`（400），与 :func:`classify_quality` 同源。

    Example:
        >>> async def demo(client):                # doctest: +SKIP
        ...     extractor = ArticleExtractor(client)
        ...     return await extractor.extract([request])
    """

    def __init__(
        self, client: AsyncHttpClient, *, min_full_chars: int = MIN_FULL_CONTENT_CHARS
    ) -> None:
        self.client = client
        self.min_full_chars = min_full_chars

    async def extract(self, requests: Sequence[ExtractionRequest]) -> List[ExtractionResult]:
        """按顺序逐条提取（结果顺序与 ``requests`` 一一对应）。

        刻意**串行**：同一批里的 URL 往往属于同一个站点，并发抓取既不给结果带来确定性，
        又会让限流与失败分类互相干扰；提取是离线批处理，吞吐靠批而不靠并发。

        Args:
            requests: 提取请求序列。

        Returns:
            与 ``requests`` 等长、同序的结果列表。
        """
        results: List[ExtractionResult] = []
        for request in requests:
            result = await self._extract_one(request)
            logger.debug(
                "extract.done",
                extra={
                    "version_id": request.version_id,
                    "method": result.method,
                    "status": result.status,
                    "quality": result.quality,
                    "error_reason": result.error_reason,
                },
            )
            results.append(result)
        return results

    async def _extract_one(self, request: ExtractionRequest) -> ExtractionResult:
        """单条请求的降级链（顺序即 :mod:`blogfeeds.processing.extract` 的模块 docstring）。"""
        feed_content = request.feed_content or ""
        if len(feed_content.strip()) >= INLINE_FULL_CONTENT_CHARS:
            return self._from_feed(request, feed_content)

        reason: Optional[str] = "no_url"
        if request.url:
            extracted_html, reason = await self._from_network(request.url)
            if extracted_html is not None:
                blocks = to_blocks(extracted_html)
                text = to_plain_text(blocks)
                if text and (len(text) >= self.min_full_chars or not feed_content.strip()):
                    # 正文够长，或"虽然短但也没有更好的东西可用"——两种都是真实正文
                    return self._from_extraction(request, text, blocks)
                reason = "content_too_short" if text else "extract_empty"
            if not feed_content.strip():
                return self._skipped(request, reason)

        if feed_content.strip():
            return self._degraded(request, feed_content, reason)
        return self._skipped(request, reason)

    async def _from_network(self, url: str) -> Tuple[Optional[str], Optional[str]]:
        """抓一次页面并抽正文；返回 ``(正文 HTML, 失败原因)``，成功时原因为 ``None``。"""
        response = await self.client.get(url)
        reason = _failure_reason(response)
        if reason is not None:
            return None, reason
        return _run_extractor(response.body, url)

    def _from_feed(self, request: ExtractionRequest, feed_content: str) -> ExtractionResult:
        """分支 1：正文随 Feed 下发（不发任何请求）。"""
        blocks = to_blocks(feed_content)
        text = to_plain_text(blocks)
        return self._build(
            request,
            blocks=blocks,
            text=text or None,
            quality=self._classify(request, content_text=text, extractor=METHOD_FEED_INLINE),
            method=METHOD_FEED_INLINE,
            extractor_version=FEED_INLINE_EXTRACTOR_VERSION,
        )

    def _from_extraction(
        self,
        request: ExtractionRequest,
        text: str,
        blocks: Sequence[TextBlock],
    ) -> ExtractionResult:
        """分支 2：trafilatura 抽到了正文（不足 ``min_full_chars`` 时是 ``L2``/``partial``）。"""
        too_short = len(text) < self.min_full_chars
        return self._build(
            request,
            blocks=blocks,
            text=text,
            quality=self._classify(request, content_text=text, extractor=METHOD_TRAFILATURA),
            method=METHOD_TRAFILATURA,
            extractor_version=TRAFILATURA_EXTRACTOR_VERSION,
            error_reason="content_too_short" if too_short else None,
        )

    def _degraded(
        self, request: ExtractionRequest, feed_content: str, reason: Optional[str]
    ) -> ExtractionResult:
        """分支 3：降级到 Feed 摘要——正文位置放摘要，但等级按"只有摘要"判（``L1``）。"""
        blocks = to_blocks(feed_content)
        text = to_plain_text(blocks)
        if not text:
            # 摘要里一个字都抠不出来（比如只有标签/图片）：按"没有可用正文"收口
            return self._skipped(request, reason)
        return self._build(
            request,
            blocks=blocks,
            text=text,
            # 中文注释：这里的 content_text 刻意传 None —— 交付的是摘要，判定必须说"没有正文"。
            quality=self._classify(request, content_text=None, extractor=None),
            method=METHOD_FEED_INLINE,
            extractor_version=FEED_INLINE_EXTRACTOR_VERSION,
            error_reason=reason,
        )

    def _skipped(self, request: ExtractionRequest, reason: Optional[str]) -> ExtractionResult:
        """分支 4：既没有正文也没有摘要。"""
        return self._build(
            request,
            blocks=(),
            text=None,
            quality=self._classify(request, content_text=None, extractor=None),
            method=METHOD_NONE,
            extractor_version=NO_EXTRACTOR_VERSION,
            error_reason=reason,
        )

    @staticmethod
    def _classify(
        request: ExtractionRequest, *, content_text: Optional[str], extractor: Optional[str]
    ) -> ContentQuality:
        """统一走 :func:`classify_quality`（等级的唯一出处，本模块不自己看长度）。

        ``truncated`` 恒为 ``False``：撞上大小上限的响应会以 ``response_too_large`` 失败返回，
        永远不会带着半截正文回来（见 ``async_http.AsyncHttpClient._read_body``）。
        """
        return classify_quality(
            title=request.title,
            summary=request.feed_content,
            content_text=content_text,
            truncated=False,
            extractor=extractor,
        )

    @staticmethod
    def _build(
        request: ExtractionRequest,
        *,
        blocks: Sequence[TextBlock],
        text: Optional[str],
        quality: ContentQuality,
        method: str,
        extractor_version: str,
        error_reason: Optional[str] = None,
    ) -> ExtractionResult:
        """装配结果：``status`` 由等级派生，``blocks`` 与 ``content_text`` 同源。"""
        return ExtractionResult(
            version_id=request.version_id,
            content_text=text,
            quality=quality.value,
            method=method,
            extractor_version=extractor_version,
            status=_STATUS_BY_QUALITY[quality],
            error_reason=error_reason,
            blocks=tuple(blocks),
        )


def _failure_reason(response: HttpResponse) -> Optional[str]:
    """把一次抓取结果分类成 ``error_reason``；可用的 200 响应返回 ``None``。

    分类名是机器可读契约：``http_403`` 之类的 ``http_<状态码>`` 来自对端，
    ``timeout`` / ``tls_error`` / ``private_address`` / ``response_too_large`` 等
    直接沿用 :class:`AsyncHttpClient` 的 ``error_code``（那里是传输层分类的唯一出处）。
    """
    if response.failure is not None:
        return response.error_code or response.failure.value
    if response.status != 200:
        return "http_%d" % response.status
    if not response.body:
        return "empty_body"
    return None


def _run_extractor(body: bytes, url: str) -> Tuple[Optional[str], Optional[str]]:
    """用 trafilatura 抽正文；返回 ``(HTML, 失败原因)``。

    取 ``output_format="html"`` 而不是默认的 ``txt``：代码块、表格、标题在 HTML 里仍是标签，
    交给 :func:`to_blocks` 才能变成结构化块（``txt`` 会把它们拍成不可区分的纯文本）。
    传 **bytes** 而不是自己 decode：编码由 trafilatura/charset 检测决定，中文页面才不会乱码。
    """
    try:
        extracted = trafilatura.extract(
            body,
            url=url,
            output_format="html",
            include_comments=False,
            include_tables=True,
            include_images=False,
            include_formatting=True,
        )
    except Exception as exc:
        # 中文注释：外部 HTML 解析器可能因极端输入抛异常；一条脏页面不得中断整批提取。
        logger.warning(
            "extract.trafilatura_failed", extra={"url": url, "error": type(exc).__name__}
        )
        return None, "extract_error"
    if not extracted:
        return None, "extract_empty"
    return extracted, None
