# 基线缺陷复现证据（BEFORE）

| 项 | 值 |
|---|---|
| 被测提交 | `811a86a5b405a0810f44086cf605667536e1c4d3`（git archive 只读副本） |
| 命令 | `python3 scripts/reproduce_p0.py` |
| 采集时间 (UTC) | 2026-12-11T09:32:27Z |
| 解释器 | Python 3.11.18 |
| 网络依赖 | 无；全部打到本机 127.0.0.1 随机端口 HTTP server |

```text
被测代码树: /private/tmp/bf-baseline
Python: 3.11.18
包名: src

D1    DirectFetcher 初始化参数不匹配   PRESENT  Traceback (most recent call last):
D2    HTTP Session 生命周期错误      PRESENT  链路无法装配，direct 抓取不可达：TypeError: DirectFetcher.__init__() missing 1 required positional argument: 'session'
D3    指定日期未传递给保存函数             PRESENT  summary=['summary_2026-12-11.md'] combined_empty=True
D4    无效 CLI 参数未报错             PRESENT  未知参数 --bogus-flag→exit 1; --date 无值→exit 1; --date 非法格式→exit 1; --chain 未知 fetcher→exit 0; 无效参数仍改写了 index.json
D5    非法 Feed 被误判为成功           PRESENT  写了 ['summary_2026-12-11.md']；index.json updated: 2 blogs, 3 entries today
D6    HTTP 错误响应被误判为成功          BLOCKED  基线 proxy_curl 硬编码代理地址，无法指向本地 server；规则级证据：curl -s 对 404 返回 exit 0
D7    合法空 Feed 被误判为失败          PRESENT  - fixture-empty.com
D8    统计数据与日期不一致               PRESENT  run_date=None; 请求日条目数=5（期望 2，实际统计了最新日期）
D9    重复执行产生不一致结果              PRESENT  不一致产物: index.json
S2    源码/文档中的硬编码凭据             PRESENT  疑似命中 2 处: 开发记录_2026-06-19.md:115, src/fetchers/node_rotate.py:13

合计 10 项：PRESENT=9  ABSENT=0  BLOCKED=1

结论: 仍有 9 项 P0 缺陷 PRESENT

exit code: 1
```
