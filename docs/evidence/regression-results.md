# P1 回归与验收证据

> 由 `scripts/verify_p1.sh` 生成；未执行项标注 NOT RUN，不做推断。

| 项 | 值 |
|---|---|
| 采集时间 (UTC) | 2026-12-14T07:20:48Z |
| 分支 | p2a/repository-governance |
| HEAD | `414a153549bb29fd5a0d8279caacb6bd54865079` |
| P1 基线 | `eaf22be9937f18480aeef16ff4fa193d51dcc69c` |
| 工作树 | dirty |
| OS | Darwin 27.3.0 arm64 |
| Python | Python 3.11.18 |

## 1. 干净环境安装

### 创建全新虚拟环境

```bash
$ uv venv --python 3.11 /tmp/p1-clean-venv
```

```text
Using CPython 3.11.18 interpreter at: /opt/homebrew/opt/python@3.11/bin/python3.11
Creating virtual environment at: /tmp/p1-clean-venv
Activate with: source /tmp/p1-clean-venv/bin/activate
```

**exit code: 0**

### uv sync --locked（锁定依赖）

```bash
$ bash -c cd '/Users/x/Desktop/codes/BlogFeeds-Ecosystem' && UV_PROJECT_ENVIRONMENT=/tmp/p1-clean-venv uv sync --locked --extra dev --quiet && /tmp/p1-clean-venv/bin/python -c 'import blogfeeds; print(blogfeeds.__version__)'
```

```text
0.3.0
```

**exit code: 0**

### 干净环境 pytest

```bash
$ /tmp/p1-clean-venv/bin/python -m pytest -q
```

```text
........................................................................ [ 20%]
........................................................................ [ 41%]
........................................................................ [ 61%]
........................................................................ [ 82%]
..............................................................           [100%]
350 passed in 69.31s (0:01:09)
```

**exit code: 0**

## 2. 静态检查

### ruff check

```bash
$ ./.venv/bin/ruff check .
```

```text
All checks passed!
```

**exit code: 0**

### ruff format --check

```bash
$ ./.venv/bin/ruff format --check .
```

```text
72 files already formatted
```

**exit code: 0**

### mypy (strict)

```bash
$ ./.venv/bin/mypy
```

```text
Success: no issues found in 41 source files
```

**exit code: 0**

## 3. 单元 / 集成 / 回归测试

### pytest 全量

```bash
$ ./.venv/bin/python -m pytest -q
```

```text
........................................................................ [ 20%]
........................................................................ [ 41%]
........................................................................ [ 61%]
........................................................................ [ 82%]
..............................................................           [100%]
350 passed in 68.06s (0:01:08)
```

**exit code: 0**

### pytest Python 3.9 矩阵

```bash
$ /tmp/bf39/bin/python -m pytest -q
```

```text
........................................................................ [ 20%]
........................................................................ [ 41%]
........................................................................ [ 61%]
........................................................................ [ 82%]
..............................................................           [100%]
350 passed in 67.84s (0:01:07)
```

**exit code: 0**

### P0 缺陷探针（应全部 ABSENT）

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

### P0 变异验证

```bash
$ ./.venv/bin/python scripts/mutation_check.py
```

```text
D4   不校验 fetcher 链名称                  FAIL -> PASS               mutated_rc=1 restored_rc=0  OK
      变异后: 1 failed, 7 passed in 4.06s
      恢复后: 8 passed in 4.06s
D8   统计最新一份 summary 而非请求日期            FAIL -> PASS               mutated_rc=1 restored_rc=0  OK
      变异后: 1 failed in 0.07s
      恢复后: 1 passed in 0.06s
D9   确定性模式下仍用墙钟                       FAIL -> PASS               mutated_rc=1 restored_rc=0  OK
      变异后: 1 failed in 0.57s
      恢复后: 1 passed in 0.57s
D5   损坏 Feed 仍算成功（忽略解析器告警）            FAIL -> PASS               mutated_rc=1 restored_rc=0  OK
      变异后: 1 failed in 0.03s
      恢复后: 1 passed in 0.02s
D6   HTTP 错误响应仍算成功（不看状态码）             FAIL -> PASS               mutated_rc=1 restored_rc=0  OK
      变异后: 1 failed in 0.58s
      恢复后: 1 passed in 0.58s
D7   合法空 Feed 仍算失败                    FAIL -> PASS               mutated_rc=1 restored_rc=0  OK
      变异后: 1 failed in 0.04s
      恢复后: 1 passed in 0.03s

变异验证通过：9 项缺陷全部能被对应回归测试捕获
```

**exit code: 0**

### ClashX 移除防回归

```bash
$ ./.venv/bin/python -m pytest tests/test_clashx_removed.py -q
```

```text
........                                                                 [100%]
8 passed in 0.10s
```

**exit code: 0**

### 采集引擎集成（真实 HTTP fixture）

```bash
$ ./.venv/bin/python -m pytest tests/test_acquisition.py tests/test_ingestion_e2e.py -q
```

```text
......................................................                   [100%]
54 passed in 26.51s
```

**exit code: 0**

### SQLite 迁移/完整性/增量

```bash
$ ./.venv/bin/python -m pytest tests/test_db.py -q
```

```text
.....................                                                    [100%]
21 passed in 0.17s
```

**exit code: 0**

## 4. 信源注册表

### sources validate（生产策略）

```bash
$ ./.venv/bin/python feed.py sources validate --json
```

```text
{
  "ok": true,
  "config": "/Users/x/Desktop/codes/BlogFeeds-Ecosystem/config/sources.yaml",
  "count": 92,
  "enabled": 92,
  "problems": []
}
```

**exit code: 0**

### sources list 计数

```bash
$ bash -c ./.venv/bin/python feed.py sources list --json | ./.venv/bin/python -c "import json,sys; d=json.load(sys.stdin); print(\"count=%d enabled=%d\" % (d[\"count\"], d[\"enabled\"]))"
```

```text
count=92 enabled=92
```

**exit code: 0**

### 迁移幂等（dry-run）

```bash
$ ./.venv/bin/python feed.py sources migrate --dry-run --json
```

```text
{
  "ok": true,
  "dry_run": true,
  "idempotent": true,
  "written": false,
  "config": "/Users/x/Desktop/codes/BlogFeeds-Ecosystem/config/sources.yaml",
  "source_count": 92,
  "report": {
    "opml_count": 92,
    "index_md_count": 92,
    "merged_count": 92,
    "url_conflicts": [
      "antirez.com: index.md=https://antirez.com/rss vs opml=http://antirez.com/rss（保留 index.md，未覆盖）"
    ],
    "only_in_opml": [],
    "only_in_index_md": [],
    "duplicate_urls": [],
    "has_conflicts": true
  }
}
```

**exit code: 0**

## 5. 数据库自检

### doctor --json

```bash
$ ./.venv/bin/python feed.py doctor --json
```

```text
      "detail": "ok"
    },
    {
      "check": "db_foreign_keys",
      "ok": true,
      "detail": "0 violations"
    },
    {
      "check": "db_path",
      "ok": true,
      "detail": "/Users/x/Desktop/codes/BlogFeeds-Ecosystem/data/blogfeeds.db"
    },
    {
      "check": "data_writable",
      "ok": true,
      "detail": "/Users/x/Desktop/codes/BlogFeeds-Ecosystem/data/raw"
    }
  ],
  "generated_at": "2026-12-14T07:25:06.188477+00:00"
}
```

**exit code: 0**

### integrity_check / foreign_key_check

```bash
$ bash -c ./.venv/bin/python -c "
from blogfeeds.domain.config import Settings
from blogfeeds.storage.database import DEFAULT_DB_RELPATH, Database
s = Settings.from_env(); db = Database(s.base_dir / DEFAULT_DB_RELPATH); db.migrate()
print(\"integrity:\", db.integrity_check()); print(\"foreign_keys:\", db.foreign_key_check()); print(\"counts:\", db.table_counts())
"
```

```text
integrity: ok
foreign_keys: []
counts: {'sources': 0, 'source_state': 0, 'crawl_runs': 0, 'fetch_attempts': 0, 'raw_objects': 0, 'articles': 0, 'article_identities': 0, 'article_versions': 0, 'article_observations': 0}
```

**exit code: 0**

## 6. CLI 契约

### feed.py --help

```bash
$ ./.venv/bin/python feed.py --help
```

```text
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

**exit code: 0（期望 0）**

### feed.py --version

```bash
$ ./.venv/bin/python feed.py --version
```

```text
blogfeeds 0.3.0
```

**exit code: 0（期望 0）**

### feed.py --list-fetchers（legacy 兼容）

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

**exit code: 0（期望 0）**

### 无效参数

```bash
$ ./.venv/bin/python feed.py --definitely-not-a-flag
```

```text
blogfeeds: 用法错误: unrecognized arguments: --definitely-not-a-flag
使用 `blogfeeds --help` 查看用法。
```

**exit code: 2（期望 2）**

### 非法日期

```bash
$ ./.venv/bin/python feed.py --date not-a-date
```

```text
blogfeeds: 用法错误: 非法日期 'not-a-date'：格式应为 YYYY-MM-DD
```

**exit code: 2（期望 2）**

### 已移除的 fetcher 给出迁移提示

```bash
$ ./.venv/bin/python feed.py --chain node_rotate
```

```text
blogfeeds: 用法错误: 参数已废弃 —— node_rotate: node_rotate 已在 P0.5 移除（ClashX 集成整体下线）。默认使用直接连接；如需代理请设置 BLOG_FEEDS_HTTP_PROXY 并用 proxy_curl（当前可用: direct, html_parse, proxy_curl, rsshub）
```

**exit code: 2（期望 2）**

### JSON stdout 必须是合法 JSON

```bash
$ bash -c ./.venv/bin/python feed.py stats --json | ./.venv/bin/python -c "import json,sys; json.load(sys.stdin); print(\"valid json\")"
```

```text
valid json
```

**exit code: 0**

## 7. 安全

### gitleaks（工作树）

```bash
$ gitleaks dir . --config .gitleaks.toml --redact --no-banner --exit-code 1
```

```text
[90m3:25PM[0m [32mINF[0m [1mscanned ~2015083 bytes (2.02 MB) in 238ms[0m
[90m3:25PM[0m [32mINF[0m [1mno leaks found[0m
```

**exit code: 0**

### 安全相关 pytest

```bash
$ ./.venv/bin/python -m pytest tests/test_secrets.py tests/test_clashx_removed.py tests/test_sources.py -q
```

```text
...............................................................          [100%]
63 passed in 0.28s
```

**exit code: 0**

> 说明：真实信源审计与基准为**手动执行**的重活，不放进 gate 脚本；

> 结果见 docs/evidence/live-source-audit.json 与 docs/evidence/benchmark-results.json。

## 8. 真实网络与基准

> 真实 92 源审计：见 `docs/evidence/live-source-audit.json`（含 baseline_sha 与逐源状态）。

> 基准与故障注入：见 `docs/evidence/benchmark-results.json`。

> 两者均在本地真实执行，**不属于 CI 必需检查**（第三方站点不可控）。


**结论：全部已执行项 PASS。**
