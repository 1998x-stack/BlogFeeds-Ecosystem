"""Fetcher 实现 —— 导入本包即触发全部 ``@register_fetcher`` 注册。

导入顺序 = 默认链路优先级：direct → proxy_curl → rsshub → html_parse

注意：历史上曾有 ``node_rotate`` 节点轮换 fetcher，已在 P0.5 整体移除
（见 docs/adr/ADR-001-remove-clashx.md）。
"""

from __future__ import annotations

from . import direct, html_parse, proxy_curl, rsshub

__all__ = ["direct", "html_parse", "proxy_curl", "rsshub"]
