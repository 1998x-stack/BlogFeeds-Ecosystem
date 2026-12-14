"""BlogFeeds-Ecosystem —— 可插拔 RSS 聚合框架。

对外稳定入口：
  * CLI:      ``feed.py``（兼容入口） / ``python -m blogfeeds`` / ``blogfeeds`` 控制台脚本
  * 库:       ``blogfeeds.application.fetch_service.IngestionRunner``

分层（自下而上，一个包一行）：
  domain/             领域契约与数据路径：errors（异常层级 + 稳定退出码）、
                      models（FetchStatus / FetchResult / FeedEntry …）、
                      config（环境变量 -> 强类型配置）、url_policy（URL 安全策略）、
                      sources（信源注册表）
  acquisition/        抓取：feedparse（解析与合法性判定）、normalize、retry、async_http、
                      state、service、registry、fetcher（Fetcher 接口与注册表）、
                      curl_transport、fetchers/*（具体抓取策略）
  storage/            SQLite 持久层：database、raw_store、repository、sqlite_state、
                      migrations/（schema）
  runtime/            基础设施：logging（结构化日志）
  application/        用例编排：fetch_service（一次抓取任务的装配与执行）
  legacy_pipeline/    旧 Markdown 产物流水线：storage（原子写入）、combined、index、core
  cli / cli_fetch / cli_sources    顶层薄协议层：参数解析、退出码映射、人类可读输出

依赖方向只自上而下：上层可以 import 下层，下层不得反向 import。
"""

from __future__ import annotations

__all__ = ["__version__"]

__version__ = "0.3.0"
