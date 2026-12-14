#!/usr/bin/env bash
# Phase 0 Gate 验证脚本
#
# 逐条执行验收命令，并把 **真实命令 + 真实退出码 + 结果摘要** 写入
# docs/evidence/gate-commands.md。
#
# 用法:  bash scripts/verify_p0.sh [--clean]
#   --clean  额外在全新虚拟环境中执行一次完整安装 + 测试（验收要求）
#
# 任何一条失败都会让脚本以非 0 退出，避免"看起来绿"。

set -uo pipefail
cd "$(dirname "$0")/.."
REPO="$(pwd)"
OUT="docs/evidence/gate-commands.md"
CLEAN=0
[ "${1:-}" = "--clean" ] && CLEAN=1

FAIL=0
: > /tmp/p0-gate.log

record() { # record <描述> <命令...>
  local desc="$1"; shift
  local out rc
  out="$("$@" 2>&1)"
  rc=$?
  {
    echo "### $desc"
    echo
    echo '```bash'
    echo "\$ $*"
    echo '```'
    echo
    echo '```text'
    echo "$out" | tail -n 25
    echo '```'
    echo
    echo "**exit code: $rc**"
    echo
    if [ "$rc" -ne 0 ]; then
      echo "> ❌ 该项未通过"
      echo
      FAIL=1
    fi
  } >> "$OUT"
  printf '[%s] %-52s exit=%s\n' "$([ "$rc" -eq 0 ] && echo OK || echo FAIL)" "$desc" "$rc" | tee -a /tmp/p0-gate.log
}

record_expect() { # record_expect <期望退出码> <描述> <命令...>
  local want="$1"; shift
  local desc="$1"; shift
  local out rc
  out="$("$@" 2>&1)"
  rc=$?
  {
    echo "### $desc"
    echo
    echo '```bash'
    echo "\$ $*"
    echo '```'
    echo
    echo '```text'
    echo "$out" | tail -n 12
    echo '```'
    echo
    echo "**exit code: ${rc}（期望 ${want}）**"
    echo
  } >> "$OUT"
  if [ "$rc" -ne "$want" ]; then
    echo "> ❌ 退出码不符（期望 ${want}，实际 ${rc}）" >> "$OUT"
    echo >> "$OUT"
    FAIL=1
    printf '[FAIL] %-52s exit=%s (期望 %s)\n' "$desc" "$rc" "$want" | tee -a /tmp/p0-gate.log
  else
    printf '[OK]   %-52s exit=%s (期望 %s)\n' "$desc" "$rc" "$want" | tee -a /tmp/p0-gate.log
  fi
}

record_note() {
  { echo "$1"; echo; } >> "$OUT"
}

{
  echo "# Phase 0 Gate 验证记录"
  echo
  echo "> 本文件由 \`scripts/verify_p0.sh\` 生成，记录**真实执行**的命令、输出摘要与退出码。"
  echo "> 未执行的项一律标注 NOT RUN，不做任何推断。"
  echo
  echo "| 项 | 值 |"
  echo "|---|---|"
  echo "| 采集时间 (UTC) | $(date -u +%Y-%m-%dT%H:%M:%SZ) |"
  echo "| 分支 | $(git rev-parse --abbrev-ref HEAD) |"
  echo "| HEAD | \`$(git rev-parse HEAD)\` |"
  echo "| 基线 | \`811a86a5b405a0810f44086cf605667536e1c4d3\` |"
  echo "| 工作树 | $([ -z "$(git status --porcelain)" ] && echo clean || echo dirty) |"
  echo "| 操作系统 | $(uname -srm) |"
  echo "| 解释器 | $(python3 -V 2>&1) / $(./.venv/bin/python -V 2>&1) |"
  echo
} > "$OUT"

if [ "$CLEAN" -eq 1 ]; then
  record_note "## 1. 全新环境安装"
  rm -rf /tmp/p0-clean-venv
  record "创建全新虚拟环境" uv venv --python 3.11 /tmp/p0-clean-venv
  VIRTUAL_ENV=/tmp/p0-clean-venv record "锁定依赖安装（uv sync --frozen）" \
    bash -c 'cd "$0" && VIRTUAL_ENV=/tmp/p0-clean-venv UV_PROJECT_ENVIRONMENT=/tmp/p0-clean-venv uv sync --frozen --extra dev --quiet && /tmp/p0-clean-venv/bin/python -c "import blogfeeds, aiohttp, feedparser; print(\"import ok\", blogfeeds.__version__)"' "$REPO"
  record "全新环境 pytest" /tmp/p0-clean-venv/bin/python -m pytest -q
else
  record_note "## 1. 全新环境安装"
  record_note "> NOT RUN（未传 \`--clean\`）。执行 \`bash scripts/verify_p0.sh --clean\` 可补跑。"
fi

record_note "## 2. 静态检查"
record "Ruff check" ./.venv/bin/ruff check .
record "Ruff format check" ./.venv/bin/ruff format --check .
record "mypy（strict）" ./.venv/bin/mypy

record_note "## 3. 单元/契约测试"
record "pytest（全量）" ./.venv/bin/python -m pytest -q
record "pytest（Python 3.9 兼容矩阵）" /tmp/bf39/bin/python -m pytest -q

record_note "## 4. CLI 契约"
record "CLI --help（退出码必须 0）" ./.venv/bin/python feed.py --help
record "CLI --version" ./.venv/bin/python feed.py --version
record "CLI --list-fetchers" ./.venv/bin/python feed.py --list-fetchers
record_expect 2 "CLI 未知参数（退出码必须 2）" ./.venv/bin/python feed.py --definitely-not-a-flag
record_expect 2 "CLI 非法日期（退出码必须 2）" ./.venv/bin/python feed.py --date not-a-date
record_expect 2 "CLI 未知 fetcher（退出码必须 2）" ./.venv/bin/python feed.py --chain nosuch

record_note "## 5. 非法配置"
record_expect 3 "非法 LOG_LEVEL（退出码必须 3）" env BLOG_FEEDS_LOG_LEVEL=LOUD ./.venv/bin/python feed.py --list-sources
record_expect 3 "不存在的 BASE_DIR（退出码必须 3）" env BLOG_FEEDS_BASE_DIR=/nonexistent-p0 ./.venv/bin/python feed.py --list-sources

record_note "## 6. 本地确定性 Feed 端到端"
record "P0 缺陷探针（期望全部 ABSENT）" ./.venv/bin/python scripts/reproduce_p0.py
record "日期处理 + 统计 + 幂等回归" ./.venv/bin/python -m pytest tests/test_date_and_stats.py tests/test_idempotency.py -q
record "本地 Feed 端到端（CLI 契约 + Feed 语义）" ./.venv/bin/python -m pytest tests/test_cli_contract.py tests/test_feed_validation.py tests/test_curl_transport.py -q
record "变异验证（9/9）" ./.venv/bin/python scripts/mutation_check.py

record_note "## 7. Secret 扫描"
record "gitleaks（工作树 + 历史）" gitleaks dir . --config .gitleaks.toml --redact --no-banner --exit-code 1
record "pytest 安全断言" ./.venv/bin/python -m pytest tests/test_secrets.py -q
record_note "> 注：\`gitleaks dir\` 只扫描当前文件；历史扫描依赖 CI 的 \`fetch-depth: 0\` + gitleaks-action（见 .github/workflows/ci.yml）。历史中的旧凭据仍存在，处置见 docs/SECURITY_MODEL.md §4。"

record_note "## 8. 历史信源与数据清点"
record "信源清单指纹校验（92 个）" ./.venv/bin/python -m pytest tests/test_registry_inventory.py -q
# P2-A 起历史数据归档：信源目录在 legacy/sources/，根目录产物在 legacy/。
# 显式写 legacy/sources 而不是 find .，否则 -maxdepth 2 只到 legacy/sources（
# {folder}/index.md 是第 3 层）会数成 0。
record "历史数据清点" bash -c '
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
  echo "opml outlines: $(grep -c xmlUrl legacy/feeds.opml)"'
record "index.json 可复现（同日两次构建逐字节一致）" bash -c '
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
  cp /tmp/p0-index-before.json legacy/index.json
  cp /tmp/p0-combined-before.md legacy/combined_raw_2026-06-19.md
  echo "legacy/ 中已提交版本已复原"'

record_note "## 9. 真实网络测试"
record_note "> **NOT RUN**。Phase 0 的验收环境不保证 92 个真实站点可达（且 GFW/限流会造成不确定结果）。"
record_note "> 真实网络验证属于 P1，需在具备代理能力的环境执行 \`python feed.py\`，并单独记录成功率。"
record_note "> 本文件中的全部 PASS 都只证明\"本地确定性环境\"下的行为。"

echo >> "$OUT"
if [ "$FAIL" -eq 0 ]; then
  echo "**结论：全部已执行项 PASS。**" >> "$OUT"
  echo "gate result: PASS"
else
  echo "**结论：存在未通过项，见上方 ❌。**" >> "$OUT"
  echo "gate result: FAIL"
fi
exit "$FAIL"
