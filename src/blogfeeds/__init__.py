"""BlogFeeds-Ecosystem —— 可插拔 RSS 聚合框架。

对外稳定入口：
  * CLI:      ``feed.py``（兼容入口） / ``python -m blogfeeds``
  * 库:       ``blogfeeds.core.run`` / ``blogfeeds.core.run_async``

分层（自下而上）：
  errors        显式异常层级 + 稳定退出码
  log           结构化日志
  config        环境变量 -> 强类型配置
  models        领域契约（FetchStatus / FetchResult / FeedEntry …）
  storage       原子写入
  fetcher       Fetcher 接口与注册表
  fetchers/*    具体抓取策略
  registry      信源注册表（index.md）
  core          流水线编排
  combined      combined_raw 生成
  index         index.json 生成
  cli           命令行解析与退出码
"""

from __future__ import annotations

__all__ = ["__version__"]

__version__ = "0.3.0"
