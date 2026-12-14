# PR 3 / 4 — feat(contracts): 引入 Feed 状态模型，修复 D5/D6/D7 误判

| 项 | 值 |
|---|---|
| 分支 | `p0/contracts`（基于 `p0/baseline`） |
| 提交 | `cb86128` |
| 基线 SHA | `811a86a5b405a0810f44086cf605667536e1c4d3` |
| 依赖前置 | PR 1、PR 2 |
| 改动量 | 14 个文件，+≈1.3k / −≈350 |

## 问题与根因

旧实现把"这份内容能不能用"的判断**散落在每个 fetcher 里**，判据统一是
`len(content) > 200` 的字节启发式；`FetchResult` 只有一个 `success: bool`，
无法同时表达"传输成功 / 内容合法 / 有条目"这三件正交的事实。

| 缺陷 | 现象 | 直接原因 |
|---|---|---|
| D5 | 被截断的 XML（`bozo=1`）只要还能解析出条目，就被静默写成 summary 并计入成功 | 判据只看字节长度，忽略解析器告警 |
| D6 | HTTP 404 的错误页正文（>200 字节）被当成成功内容 | `curl -s` 对 404 的**退出码是 0**，状态码从未被读取 |
| D7 | 语法完全合法但零条目的 Feed 被计入 `failed` | 没有 `EMPTY` 概念，`entries==0` 一律当失败 |

## 改动文件

| 文件 | 改动 |
|------|------|
| `src/blogfeeds/models.py` | 新增 `FetchStatus`(8 态)、`SUCCESS_STATUSES`(仅 `{ok,empty}`)、`FeedInspection`、`FetchResult`(status/inspection/http_status，`is_success` 属性，`ok()/fail()` 工厂) |
| `src/blogfeeds/feedparse.py` | **新增**。`inspect()` 给出 is_feed/malformed/version/entries；`classify()` 映射状态；`status_for_http()` 映射非 2xx |
| `src/blogfeeds/curl_transport.py` | **新增**。统一 curl 封装，用 `-o - --write-out <marker>%{http_code}` 取回真实状态码 |
| `src/blogfeeds/fetcher.py` | 新增 `evaluate_response()`（唯一"响应→状态"翻译）、`disabled_result()` |
| `src/blogfeeds/fetchers/direct.py` | 用 aiohttp 状态码 + `evaluate_response` |
| `src/blogfeeds/fetchers/proxy_curl.py` | 改用 `curl_transport`，404 → `HTTP_ERROR` |
| `src/blogfeeds/fetchers/node_rotate.py` | 改用 `curl_transport` + 状态模型，节点失败保留最后一个可解释原因 |
| `src/blogfeeds/fetchers/{rsshub,html_parse}.py` | 返回 `DISABLED` 而非"永远失败" |
| `src/blogfeeds/core.py` | 以 `is_success` 驱动链路；`EMPTY` 属成功并写出 `*No new entries found.*` 的 summary；失败明细 `"<status>:<detail>"` |
| `src/blogfeeds/storage.py` | 删除 `MIN_FEED_BYTES` 与 `extract_entries`（字节启发式彻底移除） |
| `tests/test_feed_validation.py` | **新增** 22 例：合法/空/截断/HTML/JSON/空响应/条目上限/状态集合锁定/端到端 |
| `tests/test_curl_transport.py` | **新增** 8 例：命令构造、marker 解析、404→HTTP_ERROR、**direct 与 curl 必须给出一致状态** |
| `tests/{test_fetchers,test_storage}.py`、`conftest.py` | 适配新契约；新增 `mixed_repo`（1 有效 + 1 空） |
| `scripts/{reproduce_p0.py,mutation_check.py}` | 探针改为"判定交给产品代码"；新增 D5/D6/D7 三条变异 |

## Before / After 证据

```
# BEFORE: 截断 Feed（bozo=1，能解出 3 条）被写成 summary 并计为成功
D5 PRESENT  写了 ['summary_2026-06-19.md']；Done: 1/1 feeds saved

# AFTER
D5 ABSENT   未写入 summary，已判失败（detail = "malformed:bozo=SAXParseException"）
```

```
# BEFORE: curl -s 对 404 → 退出码 0 → 内容被当成功
$ curl -s http://127.0.0.1:PORT/error404.html > /dev/null; echo $?
0

# AFTER: fetcher 层诚实回报状态
FETCHER_OK=False STATUS=http_error  (proxy_curl, HTTP 404)
```

```
# BEFORE: 合法空 Feed → FAIL
  [2/2] fixture-b.com ... FAIL (tried: stub)
# AFTER
  [2/2] fixture-empty.com ... EMPTY (0 entries, valid feed via direct)
=== Done: 1/2 feeds saved (empty: 1) ===   → 退出码 0
```

## 回归测试

| 缺陷 | 测试 |
|------|------|
| D5 | `test_truncated_feed_is_malformed_and_fails`、`test_malformed_feed_does_not_write_summary`（端到端：不产 summary、计入 `failed`、detail 以 `malformed` 开头） |
| D6 | `test_proxy_curl_reports_http_error_for_404`、`test_http_status_mapping`、`test_parse_output_splits_body_and_status` |
| D7 | `test_valid_empty_feed_is_success_not_failure`、`test_success_status_set_is_exactly_ok_and_empty`、`test_empty_feed_does_not_fail_the_run`（退出码 0）、`test_empty_feed_is_counted_separately_in_index` |
| 判定不分叉 | `test_direct_and_curl_agree_on_status`（5 个 fixture 逐一比对两种传输层状态） |

**红-绿证据**：`mutation_check.py` 新增 D5（忽略 `bozo`）、D6（不看状态码）、D7（把 `EMPTY` 移出成功集合），
三条变异全部 `FAIL → PASS`（9/9，见 `docs/evidence/mutation-check.md`）。

## 实际执行结果

| 命令 | 结果 |
|------|------|
| `pytest -q`（3.11.18） | **109 passed**（新增 21 例） |
| `pytest -q`（3.9.6） | **109 passed** |
| `ruff check .` / `ruff format --check .` | 通过 / 35 files already formatted |
| `mypy` | Success: no issues found in 21 source files |
| `scripts/reproduce_p0.py` | **10/10 ABSENT**，exit 0 |
| `scripts/mutation_check.py` | **9/9** 捕获 |

## 安全影响

* 错误页/垃圾内容不再写入 summary，减少下游（含未来 LLM 管线）被污染的风险。
* 无新增凭据；`curl_transport` 的日志只记 exit code 与 stderr 末行，不含 header。

## 已知限制

* `strict_feed_validation=1`（默认）会把"能解析但损坏"的 Feed 判失败；容忍模式
  `BLOG_FEEDS_STRICT_FEED_VALIDATION=0` 可降级为 `OK`，但 `inspection.malformed` 仍保留痕迹。
* 空 Feed 现在**会**写一份 `*No new entries found.*` 的 summary（记录"当天检查过"），
  因此 `combined_raw` 中会出现这类空段落。
* 无重试/退避（P1）。`node_rotate` 覆盖率仍低（需真实 ClashX）。

## 回滚策略

```bash
git revert cb86128
```
⚠️ 回滚会使 D5/D6/D7 复现，并让 `reproduce_p0.py` 重新报 3 项 PRESENT。
不建议单独回滚；若确需回滚，应同时回滚 PR 2（二者契约耦合）。
