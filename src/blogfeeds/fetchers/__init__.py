"""Fetcher 实现 —— 导入本包即触发全部 ``@register_fetcher`` 注册。

导入顺序 = 默认链路优先级：direct → proxy_curl → node_rotate → rsshub → html_parse
"""

from __future__ import annotations

from . import (
    direct,
    html_parse,
    node_rotate,
    proxy_curl,
    rsshub,
)

__all__ = ["direct", "html_parse", "node_rotate", "proxy_curl", "rsshub"]
