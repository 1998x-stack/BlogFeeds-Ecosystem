"""抓取层：把"一个 URL"变成"一份诚实的抓取结果"。

包含：HTTP 客户端与重试（``async_http`` / ``retry``）、内容解析与归一化
（``feedparse`` / ``normalize``）、传输实现（``curl_transport``）、fetcher 接口与
注册表（``fetcher`` / ``fetchers``）、抓取编排（``service``）、条件请求状态
（``state``）、信源注册表（``registry``）。
"""

from __future__ import annotations
