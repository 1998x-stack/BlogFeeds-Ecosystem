# Phase 0 Gate 验证记录

> 本文件由 `scripts/verify_p0.sh` 生成，记录**真实执行**的命令、输出摘要与退出码。
> 未执行的项一律标注 NOT RUN，不做任何推断。

| 项 | 值 |
|---|---|
| 采集时间 (UTC) | 2026-12-14T07:16:28Z |
| 分支 | p2a/repository-governance |
| HEAD | `414a153549bb29fd5a0d8279caacb6bd54865079` |
| 基线 | `811a86a5b405a0810f44086cf605667536e1c4d3` |
| 工作树 | dirty |
| 操作系统 | Darwin 27.3.0 arm64 |
| 解释器 | Python 3.9.6 / Python 3.11.18 |

## 1. 全新环境安装

### 创建全新虚拟环境

```bash
$ uv venv --python 3.11 /tmp/p0-clean-venv
```

```text
Using CPython 3.11.18 interpreter at: /opt/homebrew/opt/python@3.11/bin/python3.11
Creating virtual environment at: /tmp/p0-clean-venv
Activate with: source /tmp/p0-clean-venv/bin/activate
```

**exit code: 0**

### 锁定依赖安装（uv sync --frozen）

```bash
$ bash -c cd "$0" && VIRTUAL_ENV=/tmp/p0-clean-venv UV_PROJECT_ENVIRONMENT=/tmp/p0-clean-venv uv sync --frozen --extra dev --quiet && /tmp/p0-clean-venv/bin/python -c "import blogfeeds, aiohttp, feedparser; print(\"import ok\", blogfeeds.__version__)" /Users/x/Desktop/codes/BlogFeeds-Ecosystem
```

```text
import ok 0.3.0
```

**exit code: 0**

### 全新环境 pytest

```bash
$ /tmp/p0-clean-venv/bin/python -m pytest -q
```

```text
........................................................................ [ 20%]
........................................................................ [ 41%]
........................................................................ [ 61%]
........................................................................ [ 82%]
..............................................................           [100%]
350 passed in 73.12s (0:01:13)
```

**exit code: 0**

## 2. 静态检查

### Ruff check

```bash
$ ./.venv/bin/ruff check .
```

```text
All checks passed!
```

**exit code: 0**

### Ruff format check

```bash
$ ./.venv/bin/ruff format --check .
```

```text
72 files already formatted
```

**exit code: 0**

### mypy（strict）

```bash
$ ./.venv/bin/mypy
```

```text
Success: no issues found in 41 source files
```

**exit code: 0**

## 3. 单元/契约测试

### pytest（全量）

```bash
$ ./.venv/bin/python -m pytest -q
```

```text
........................................................................ [ 20%]
........................................................................ [ 41%]
........................................................................ [ 61%]
........................................................................ [ 82%]
..............................................................           [100%]
350 passed in 68.37s (0:01:08)
```

**exit code: 0**

### pytest（Python 3.9 兼容矩阵）

```bash
$ /tmp/bf39/bin/python -m pytest -q
```

```text
........................................................................ [ 20%]
........................................................................ [ 41%]
........................................................................ [ 61%]
........................................................................ [ 82%]
..............................................................           [100%]
350 passed in 68.15s (0:01:08)
```

**exit code: 0**

## 4. CLI 契约

### CLI --help（退出码必须 0）

```bash
$ ./.venv/bin/python feed.py --help
```

```text
    runs             查看运行记录
    articles         查看文章
    stats            数据库统计
    doctor           环境/配置/数据库自检
    export           导出文章

options:
  -h, --help         show this help message and exit
  --date YYYY-MM-DD  指定运行日期（默认：北京时间当天）
  --chain NAMES      逗号分隔的 fetcher 链，例如 direct,proxy_curl
  --build-raw        只重建 combined_raw 与 index.json，不抓取（无任何可重建内容时退出码 3）
  --list-fetchers    列出已注册的 fetcher
  --list-sources     列出全部信源
  --deterministic    确定性输出：generated_at 固定为运行日期，便于字节级回归
  --log-level LEVEL  日志级别 DEBUG/INFO/WARNING/ERROR（覆盖 BLOG_FEEDS_LOG_LEVEL）
  --log-format FMT   日志格式（覆盖 BLOG_FEEDS_LOG_FORMAT）
  --version          show program's version number and exit

退出码:
  0  成功（含"合法空 Feed"）
  2  命令行用法错误
  3  配置错误
  4  部分信源失败
  5  全部信源失败
  6  内部错误
```

**exit code: 0**

### CLI --version

```bash
$ ./.venv/bin/python feed.py --version
```

```text
blogfeeds 0.3.0
```

**exit code: 0**

### CLI --list-fetchers

```bash
$ ./.venv/bin/python feed.py --list-fetchers
```

```text
Registered fetchers (in chain order):
  direct       yes       通过 aiohttp 直连抓取。最快，但部分站点在受限网络下不可达。
  html_parse   no        解析站点首页 HTML 寻找 RSS 链接（Phase 2 计划实现）。
  proxy_curl   yes       通过子进程 curl 抓取，可选经 HTTP 代理。
  rsshub       no        通过自建 RSSHub 实例抓取（Phase 1 计划实现）。
```

**exit code: 0**

### CLI 未知参数（退出码必须 2）

```bash
$ ./.venv/bin/python feed.py --definitely-not-a-flag
```

```text
blogfeeds: 用法错误: unrecognized arguments: --definitely-not-a-flag
使用 `blogfeeds --help` 查看用法。
```

**exit code: 2（期望 2）**

### CLI 非法日期（退出码必须 2）

```bash
$ ./.venv/bin/python feed.py --date not-a-date
```

```text
blogfeeds: 用法错误: 非法日期 'not-a-date'：格式应为 YYYY-MM-DD
```

**exit code: 2（期望 2）**

### CLI 未知 fetcher（退出码必须 2）

```bash
$ ./.venv/bin/python feed.py --chain nosuch
```

```text
blogfeeds: 用法错误: 未知 fetcher: nosuch（可用: direct, html_parse, proxy_curl, rsshub）
```

**exit code: 2（期望 2）**

## 5. 非法配置

### 非法 LOG_LEVEL（退出码必须 3）

```bash
$ env BLOG_FEEDS_LOG_LEVEL=LOUD ./.venv/bin/python feed.py --list-sources
```

```text
blogfeeds: 配置错误: BLOG_FEEDS_LOG_LEVEL='LOUD' 非法，可选: DEBUG, INFO, WARNING, ERROR, CRITICAL
```

**exit code: 3（期望 3）**

### 不存在的 BASE_DIR（退出码必须 3）

```bash
$ env BLOG_FEEDS_BASE_DIR=/nonexistent-p0 ./.venv/bin/python feed.py --list-sources
```

```text
blogfeeds: 配置错误: 数据根目录不存在: /nonexistent-p0（可通过 BLOG_FEEDS_BASE_DIR 指定）
```

**exit code: 3（期望 3）**

## 6. 本地确定性 Feed 端到端

### P0 缺陷探针（期望全部 ABSENT）

```bash
$ ./.venv/bin/python scripts/reproduce_p0.py
```

```text
被测代码树: /Users/x/Desktop/codes/BlogFeeds-Ecosystem
Python: 3.11.18
包名: blogfeeds

D1    DirectFetcher 初始化参数不匹配   ABSENT   CHAIN_OK 2
D2    HTTP Session 生命周期错误      ABSENT   direct 抓取可用且 session 已释放
D3    指定日期未传递给保存函数             ABSENT   summary/combined 均为请求日期
D4    无效 CLI 参数未报错             ABSENT   4 类无效参数均被拒绝
D5    非法 Feed 被误判为成功           ABSENT   未写入 summary，已判失败
D6    HTTP 错误响应被误判为成功          ABSENT   FETCHER_OK=False STATUS=http_error
D7    合法空 Feed 被误判为失败          ABSENT   === Done: 0/1 feeds saved (empty: 1) ===
D8    统计数据与日期不一致               ABSENT   统计已绑定请求日期
D9    重复执行产生不一致结果              ABSENT   两次执行字节一致
S2    源码/文档中的硬编码凭据             ABSENT   未发现硬编码凭据

合计 10 项：PRESENT=0  ABSENT=10  BLOCKED=0

结论: 全部 P0 缺陷 ABSENT
```

**exit code: 0**

### 日期处理 + 统计 + 幂等回归

```bash
$ ./.venv/bin/python -m pytest tests/test_date_and_stats.py tests/test_idempotency.py -q
```

```text
............                                                             [100%]
12 passed in 4.74s
```

**exit code: 0**

### 本地 Feed 端到端（CLI 契约 + Feed 语义）

```bash
$ ./.venv/bin/python -m pytest tests/test_cli_contract.py tests/test_feed_validation.py tests/test_curl_transport.py -q
```

```text
...............................................                          [100%]
47 passed in 16.62s
```

**exit code: 0**

### 变异验证（9/9）

```bash
$ ./.venv/bin/python scripts/mutation_check.py
```

```text
      变异后: 1 error in 0.09s
      恢复后: 1 passed in 0.59s
D3   保存时忽略 run_date                   FAIL -> PASS               mutated_rc=1 restored_rc=0  OK
      变异后: 1 failed in 0.58s
      恢复后: 1 passed in 0.58s
D4   不校验 fetcher 链名称                  FAIL -> PASS               mutated_rc=1 restored_rc=0  OK
      变异后: 1 failed, 7 passed in 4.05s
      恢复后: 8 passed in 4.05s
D8   统计最新一份 summary 而非请求日期            FAIL -> PASS               mutated_rc=1 restored_rc=0  OK
      变异后: 1 failed in 0.07s
      恢复后: 1 passed in 0.06s
D9   确定性模式下仍用墙钟                       FAIL -> PASS               mutated_rc=1 restored_rc=0  OK
      变异后: 1 failed in 0.57s
      恢复后: 1 passed in 0.57s
D5   损坏 Feed 仍算成功（忽略解析器告警）            FAIL -> PASS               mutated_rc=1 restored_rc=0  OK
      变异后: 1 failed in 0.04s
      恢复后: 1 passed in 0.05s
D6   HTTP 错误响应仍算成功（不看状态码）             FAIL -> PASS               mutated_rc=1 restored_rc=0  OK
      变异后: 1 failed in 0.59s
      恢复后: 1 passed in 0.59s
D7   合法空 Feed 仍算失败                    FAIL -> PASS               mutated_rc=1 restored_rc=0  OK
      变异后: 1 failed in 0.04s
      恢复后: 1 passed in 0.03s

变异验证通过：9 项缺陷全部能被对应回归测试捕获
```

**exit code: 0**

## 7. Secret 扫描

### gitleaks（工作树 + 历史）

```bash
$ gitleaks dir . --config .gitleaks.toml --redact --no-banner --exit-code 1
```

```text
[90m3:20PM[0m [32mINF[0m [1mscanned ~2015083 bytes (2.02 MB) in 223ms[0m
[90m3:20PM[0m [32mINF[0m [1mno leaks found[0m
```

**exit code: 0**

### pytest 安全断言

```bash
$ ./.venv/bin/python -m pytest tests/test_secrets.py -q
```

```text
......                                                                   [100%]
6 passed in 0.12s
```

**exit code: 0**

> 注：`gitleaks dir` 只扫描当前文件；历史扫描依赖 CI 的 `fetch-depth: 0` + gitleaks-action（见 .github/workflows/ci.yml）。历史中的旧凭据仍存在，处置见 docs/SECURITY.md §4。

## 8. 历史信源与数据清点

### 信源清单指纹校验（92 个）

```bash
$ ./.venv/bin/python -m pytest tests/test_registry_inventory.py -q
```

```text
..........                                                               [100%]
10 passed in 0.03s
```

**exit code: 0**

### 历史数据清点

```bash
$ bash -c 
  set -eu
  # 路径不存在时 find 仍会输出 0 行（只是退出码非 0），显式挡一道避免"静默数成 0"
  if [ ! -d legacy/sources ]; then
    echo "legacy/sources 不存在（历史数据未归档？）"
    exit 1
  fi
  echo "index.md: $(find legacy/sources -maxdepth 2 -name index.md | wc -l | tr -d " ")"
  # P2-A Task 3 已删除 92 个重复 crawler.py（注册表全覆盖、0 引用，证据见
  # docs/evidence/P2/crawler-removal.json），因此这里应恒为 0；非 0 说明它们又回流了。
  echo "crawler.py（P2-A 已删除，应恒为 0）: $(find legacy/sources -maxdepth 2 -name crawler.py | wc -l | tr -d " ")"
  echo "summary_*.md: $(find legacy/sources -name "summary_*.md" | wc -l | tr -d " ")"
  echo "combined_raw_*.md: $(ls legacy/combined_raw_*.md 2>/dev/null | wc -l | tr -d " ")"
  echo "opml outlines: $(grep -c xmlUrl legacy/feeds.opml)"
```

```text
index.md: 92
crawler.py（P2-A 已删除，应恒为 0）: 0
summary_*.md: 21
combined_raw_*.md: 1
opml outlines: 92
```

**exit code: 0**

### index.json 可复现（同日两次构建逐字节一致）

```bash
$ bash -c 
  set -eu
  # 注意：不要用 `cmd && echo` 形式作断言——set -e 对 && 左侧失败不生效，
  # 会导致“假绿”。一律用显式 if + exit 1。
  assert_same() {
    if cmp -s "$1" "$2"; then
      echo "OK  $3"
    else
      echo "FAIL $3"
      exit 1
    fi
  }
  # P2-A 起已提交的产物在 legacy/ 下，而 index/combined 生成器只扫描
  # exports_dir（= base_dir/data/exports）下的 {folder}/Daily/summary_*.md，
  # 所以用一份临时工作区把 legacy/sources/ 铺成 exports_dir 的布局再构建；
  # 构建目标始终是临时目录，legacy/ 里的历史产物只读。
  WORK=/tmp/p0-index-repro
  rm -rf "$WORK"
  mkdir -p "$WORK/data/exports"
  cp -a legacy/sources/. "$WORK/data/exports/"
  cp legacy/index.json /tmp/p0-index-before.json
  cp legacy/combined_raw_2026-06-19.md /tmp/p0-combined-before.md
  BLOG_FEEDS_DETERMINISTIC=1 BLOG_FEEDS_BASE_DIR="$WORK" ./.venv/bin/python feed.py --build-raw --date 2026-06-19 >/dev/null
  cp "$WORK/data/exports/index.json" /tmp/p0-index-1.json
  cp "$WORK/data/exports/combined_raw_2026-06-19.md" /tmp/p0-combined-1.md
  BLOG_FEEDS_DETERMINISTIC=1 BLOG_FEEDS_BASE_DIR="$WORK" ./.venv/bin/python feed.py --build-raw --date 2026-06-19 >/dev/null
  assert_same /tmp/p0-index-1.json "$WORK/data/exports/index.json" "index.json 两次构建逐字节一致"
  assert_same /tmp/p0-combined-1.md "$WORK/data/exports/combined_raw_2026-06-19.md" "combined 两次构建逐字节一致"
  assert_same /tmp/p0-index-before.json "$WORK/data/exports/index.json" "与 legacy/ 中已提交版本一致（可复现）"
  assert_same /tmp/p0-combined-before.md "$WORK/data/exports/combined_raw_2026-06-19.md" "combined 与 legacy/ 中已提交版本一致"
```

```text
2026-12-14T15:20:46+0800 INFO    combined.written date=2026-06-19 sources=21
2026-12-14T15:20:46+0800 INFO    index.written date=2026-06-19 blogs=92 entries_on_date=208
2026-12-14T15:20:46+0800 INFO    combined.written date=2026-06-19 sources=21
2026-12-14T15:20:46+0800 INFO    index.written date=2026-06-19 blogs=92 entries_on_date=208
OK  index.json 两次构建逐字节一致
OK  combined 两次构建逐字节一致
OK  与 legacy/ 中已提交版本一致（可复现）
OK  combined 与 legacy/ 中已提交版本一致
```

**exit code: 0**

## 9. 真实网络测试

> **NOT RUN**。Phase 0 的验收环境不保证 92 个真实站点可达（且 GFW/限流会造成不确定结果）。

> 真实网络验证属于 P1，需在具备代理能力的环境执行 `python feed.py`，并单独记录成功率。

> 本文件中的全部 PASS 都只证明"本地确定性环境"下的行为。


**结论：全部已执行项 PASS。**
