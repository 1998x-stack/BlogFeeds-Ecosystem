"""正文提取：显式 Feed content > 网页提取 > 摘要 > 标题。

网页完整性未知时保守 L2；长度不是全文证据。所有网络仍走 AsyncHttpClient。
"""

from __future__ import annotations

import hashlib
import warnings
from dataclasses import dataclass
from typing import List, Optional, Sequence, Tuple

from ..acquisition.async_http import AsyncHttpClient, HttpResponse
from ..domain.quality import MIN_FULL_CONTENT_CHARS, ContentQuality, classify_quality
from ..runtime.logging import get_logger
from .html import TextBlock, to_blocks_with_status, to_plain_text

with warnings.catch_warnings():
    # 中文注释：trafilatura -> courlan -> urllib3.contrib.socks 在 import 时对"未装 PySocks"
    # 发 DependencyWarning。入库路径是 DIRECT only（G38），本项目从不使用 SOCKS 代理，
    # 这条警告是噪声；而全局 warnings 策略是"警告即错误"（见 pyproject filterwarnings），
    # 所以只在这一次 import 的范围内忽略，不改变其它任何地方的严格性。
    warnings.simplefilter("ignore")
    import trafilatura

logger = get_logger("extract")

#: 历史兼容常量；不再作为正文完整性判据。
INLINE_FULL_CONTENT_CHARS = 1200

#: 提取方法取值（写入 ``article_versions.extraction_method``）
METHOD_FEED_INLINE = "feed_inline"
METHOD_TRAFILATURA = "trafilatura"
METHOD_NONE = "none"

#: 正文来自 Feed 时的提取器版本串（``feed_inline@1``：本模块的块解析规则版本）
FEED_INLINE_EXTRACTOR_VERSION = "feed_inline@2"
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
        feed_content: 兼容旧调用的摘要字段；inline_content 才是明确的 Feed content。
        title: 标题（传给 :func:`classify_quality`；标题永远不提升等级）。
    """

    article_id: str
    version_id: str
    url: Optional[str]
    feed_content: Optional[str]
    title: Optional[str]
    inline_content: Optional[str] = None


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
        min_full_chars: 网页正文与已有摘要之间选择的阈值，默认 400；不证明完整。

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
        """区分显式正文和摘要；优先保留已有正文。"""
        summary = request.feed_content or ""
        if request.inline_content:
            blocks, incomplete = _parse_content(request.inline_content)
            if blocks:
                text = to_plain_text(blocks)
                quality = classify_quality(
                    title=request.title,
                    summary=None,
                    content_text=text,
                    truncated=incomplete or _looks_partial(text),
                    extractor=METHOD_FEED_INLINE,
                )
                return self._build(
                    request,
                    blocks=blocks,
                    text=text,
                    quality=quality,
                    method=METHOD_FEED_INLINE,
                    extractor_version=FEED_INLINE_EXTRACTOR_VERSION,
                    source_kind="feed_content",
                    error_reason=(
                        "incomplete_content"
                        if quality == ContentQuality.L2_PARTIAL_CONTENT
                        else None
                    ),
                )

        reason: Optional[str] = "no_url"
        if request.url:
            response = await self.client.get(request.url)
            reason = _failure_reason(response)
            if reason is None:
                extracted, reason = _run_extractor(response.body, response.final_url)
                if extracted:
                    blocks, incomplete = _parse_content(extracted)
                    text = to_plain_text(blocks)
                    if text and (len(text) >= self.min_full_chars or not summary.strip()):
                        return self._from_page(request, response, text, blocks, incomplete)
                    reason = "content_too_short" if text else "extract_empty"

        blocks, _ = _parse_content(summary)
        if blocks:
            return self._build(
                request,
                blocks=blocks,
                text=to_plain_text(blocks),
                quality=ContentQuality.L1_FEED_SUMMARY,
                method=METHOD_FEED_INLINE,
                extractor_version=FEED_INLINE_EXTRACTOR_VERSION,
                source_kind="feed_summary",
                error_reason=reason,
            )
        return self._build(
            request,
            blocks=(),
            text=None,
            quality=ContentQuality.L0_TITLE_ONLY,
            method=METHOD_NONE,
            extractor_version=NO_EXTRACTOR_VERSION,
            source_kind="title_only",
            error_reason=reason,
        )

    def _from_page(
        self,
        request: ExtractionRequest,
        response: HttpResponse,
        text: str,
        blocks: Sequence[TextBlock],
        incomplete: bool,
    ) -> ExtractionResult:
        """页面正文无法单凭长度证明完整；原始网页只留摘要哈希，不默认保存字节。"""
        reason = "completeness_unverified"
        if len(text) < self.min_full_chars:
            reason = "content_too_short"
        elif incomplete or _looks_partial(text):
            reason = "incomplete_content"
        return self._build(
            request,
            blocks=blocks,
            text=text,
            quality=ContentQuality.L2_PARTIAL_CONTENT,
            method=METHOD_TRAFILATURA,
            extractor_version=TRAFILATURA_EXTRACTOR_VERSION,
            source_kind="web_page",
            raw_sha256=hashlib.sha256(response.body).hexdigest(),
            error_reason=reason,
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
        source_kind: str,
        error_reason: Optional[str] = None,
        raw_sha256: Optional[str] = None,
    ) -> ExtractionResult:
        """装配不可变结果；状态由覆盖等级派生。"""
        return ExtractionResult(
            version_id=request.version_id,
            content_text=text,
            quality=quality.value,
            method=method,
            extractor_version=extractor_version,
            status=_STATUS_BY_QUALITY[quality],
            error_reason=error_reason,
            blocks=tuple(blocks),
            source_kind=source_kind,
            raw_sha256=raw_sha256,
        )


def _parse_content(html: str) -> Tuple[List[TextBlock], bool]:
    """排除仅由图片 URL 构成的伪正文；保留真实文本与技术结构。"""
    blocks, incomplete = to_blocks_with_status(html)
    return [block for block in blocks if block.kind != "image" and block.text.strip()], incomplete


def _looks_partial(text: str) -> bool:
    """有限启发式：明显付费墙/阅读全文提示；不是完整性检测器。"""
    lowered = text.casefold()
    return any(
        marker in lowered
        for marker in (
            "subscribe to continue",
            "read the full article",
            "continue reading",
            "members only",
            "订阅后继续阅读",
            "付费后阅读全文",
            "阅读全文请",
        )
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
