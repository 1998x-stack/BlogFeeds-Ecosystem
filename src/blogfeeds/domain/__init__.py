"""领域层：领域契约与纯数据 —— 模块级不 import 任何项目内其他包。

包含：``errors``（异常层级 + 退出码）、``models``（抓取/条目契约）、
``config``（环境变量 -> 强类型配置与仓库路径）、``url_policy``（URL 与出站安全策略）、
``sources``（信源定义与校验）。

唯一的例外是 :func:`blogfeeds.domain.sources.migrate_from_legacy` 内部的**函数内**
``import``（它复用了 ``acquisition/registry.py`` 里扫 ``index.md`` / 解析 OPML 的实现）。
那是一次性的历史迁移路径，只在实际调用时建立 ``domain → acquisition`` 边，P2-B 退休 legacy
Markdown 流水线后随之删除；完整说明见 ``docs/ARCHITECTURE.md`` §2。
"""

from __future__ import annotations
