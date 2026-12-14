"""领域层：领域契约与纯数据 —— 不 import 任何项目内其他包。

包含：``errors``（异常层级 + 退出码）、``models``（抓取/条目契约）、
``config``（环境变量 -> 强类型配置与仓库路径）、``url_policy``（URL 与出站安全策略）、
``sources``（信源定义与校验）。
"""

from __future__ import annotations
