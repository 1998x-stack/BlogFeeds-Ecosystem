"""处理层：把"一段拿到的内容"变成"可检索、可审计的结构"。

包含：``html``（安全 HTML → 结构化文本块）与 ``extract``（正文提取器：feed_inline >
trafilatura > 确定性降级）。两层都是**纯本地处理**：不执行脚本、不加载图片、不自己发
HTTP（抓取一律经 ``async_http.AsyncHttpClient``，URL 策略与地址钉住才不会被绕过）。
"""

from __future__ import annotations
