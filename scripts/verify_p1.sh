#!/usr/bin/env bash
# P1 Gate 验证脚本（G1）
#
# 逐条执行验收命令，把 **真实命令 + 真实退出码 + 结果摘要** 写入
# docs/evidence/regression-results.md。
#
# 用法: bash scripts/verify_p1.sh [--clean]
#   --clean  额外在全新虚拟环境里安装并跑一次全量测试

set -uo pipefail
cd "$(dirname "$0")/.."
REPO="$(pwd)"
OUT="docs/evidence/regression-results.md"
CLEAN=0
[ "${1:-}" = "--clean" ] && CLEAN=1

FAIL=0
: > /tmp/p1-gate.log

record() {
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
    echo "$out" | tail -n 20
    echo '```'
    echo
    echo "**exit code: ${rc}**"
    echo
    if [ "$rc" -ne 0 ]; then echo "> ❌ 未通过"; echo; fi
  } >> "$OUT"
  if [ "$rc" -ne 0 ]; then FAIL=1; fi
  printf '[%s] %-56s exit=%s\n' "$([ "$rc" -eq 0 ] && echo OK || echo FAIL)" "$desc" "$rc" | tee -a /tmp/p1-gate.log
}

record_expect() {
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
    echo "> ❌ 退出码不符（期望 ${want}，实际 ${rc}）" >> "$OUT"; echo >> "$OUT"; FAIL=1
    printf '[FAIL] %-56s exit=%s (期望 %s)\n' "$desc" "$rc" "$want" | tee -a /tmp/p1-gate.log
  else
    printf '[OK]   %-56s exit=%s (期望 %s)\n' "$desc" "$rc" "$want" | tee -a /tmp/p1-gate.log
  fi
}

record_note() { { echo "$1"; echo; } >> "$OUT"; }

{
  echo "# P1 回归与验收证据"
  echo
  echo "> 由 \`scripts/verify_p1.sh\` 生成；未执行项标注 NOT RUN，不做推断。"
  echo
  echo "| 项 | 值 |"
  echo "|---|---|"
  echo "| 采集时间 (UTC) | $(date -u +%Y-%m-%dT%H:%M:%SZ) |"
  echo "| 分支 | $(git rev-parse --abbrev-ref HEAD) |"
  echo "| HEAD | \`$(git rev-parse HEAD)\` |"
  echo "| P1 基线 | \`eaf22be9937f18480aeef16ff4fa193d51dcc69c\` |"
  echo "| 工作树 | $([ -z "$(git status --porcelain)" ] && echo clean || echo dirty) |"
  echo "| OS | $(uname -srm) |"
  echo "| Python | $(./.venv/bin/python -V 2>&1) |"
  echo
} > "$OUT"

if [ "$CLEAN" -eq 1 ]; then
  record_note "## 1. 干净环境安装"
  rm -rf /tmp/p1-clean-venv
  record "创建全新虚拟环境" uv venv --python 3.11 /tmp/p1-clean-venv
  record "uv sync --locked（锁定依赖）" bash -c "cd '$REPO' && UV_PROJECT_ENVIRONMENT=/tmp/p1-clean-venv uv sync --locked --extra dev --quiet && /tmp/p1-clean-venv/bin/python -c 'import blogfeeds; print(blogfeeds.__version__)'"
  record "干净环境 pytest" /tmp/p1-clean-venv/bin/python -m pytest -q
else
  record_note "## 1. 干净环境安装"
  record_note "> NOT RUN（未传 --clean）"
fi

record_note "## 2. 静态检查"
record "ruff check" ./.venv/bin/ruff check .
record "ruff format --check" ./.venv/bin/ruff format --check .
record "mypy (strict)" ./.venv/bin/mypy

record_note "## 3. 单元 / 集成 / 回归测试"
record "pytest 全量" ./.venv/bin/python -m pytest -q
record "pytest Python 3.9 矩阵" /tmp/bf39/bin/python -m pytest -q
record "P0 缺陷探针（应全部 ABSENT）" ./.venv/bin/python scripts/reproduce_p0.py
record "P0 变异验证" ./.venv/bin/python scripts/mutation_check.py
record "ClashX 移除防回归" ./.venv/bin/python -m pytest tests/test_clashx_removed.py -q
record "采集引擎集成（真实 HTTP fixture）" ./.venv/bin/python -m pytest tests/test_acquisition.py tests/test_ingestion_e2e.py -q
record "SQLite 迁移/完整性/增量" ./.venv/bin/python -m pytest tests/test_db.py -q

record_note "## 4. 信源注册表"
record "sources validate（生产策略）" ./.venv/bin/python feed.py sources validate --json
record "sources list 计数" bash -c './.venv/bin/python feed.py sources list --json | ./.venv/bin/python -c "import json,sys; d=json.load(sys.stdin); print(\"count=%d enabled=%d\" % (d[\"count\"], d[\"enabled\"]))"'
record "迁移幂等（dry-run）" ./.venv/bin/python feed.py sources migrate --dry-run --json

record_note "## 5. 数据库自检"
record "doctor --json" ./.venv/bin/python feed.py doctor --json
record "integrity_check / foreign_key_check" bash -c './.venv/bin/python -c "
from blogfeeds.domain.config import Settings
from blogfeeds.storage.database import DEFAULT_DB_RELPATH, Database
s = Settings.from_env(); db = Database(s.base_dir / DEFAULT_DB_RELPATH); db.migrate()
print(\"integrity:\", db.integrity_check()); print(\"foreign_keys:\", db.foreign_key_check()); print(\"counts:\", db.table_counts())
"'

record_note "## 6. CLI 契约"
record_expect 0 "feed.py --help" ./.venv/bin/python feed.py --help
record_expect 0 "feed.py --version" ./.venv/bin/python feed.py --version
record_expect 0 "feed.py --list-fetchers（legacy 兼容）" ./.venv/bin/python feed.py --list-fetchers
record_expect 2 "无效参数" ./.venv/bin/python feed.py --definitely-not-a-flag
record_expect 2 "非法日期" ./.venv/bin/python feed.py --date not-a-date
record_expect 2 "已移除的 fetcher 给出迁移提示" ./.venv/bin/python feed.py --chain node_rotate
record "JSON stdout 必须是合法 JSON" bash -c './.venv/bin/python feed.py stats --json | ./.venv/bin/python -c "import json,sys; json.load(sys.stdin); print(\"valid json\")"'

record_note "## 7. 安全"
record "gitleaks（工作树）" gitleaks dir . --config .gitleaks.toml --redact --no-banner --exit-code 1
record "安全相关 pytest" ./.venv/bin/python -m pytest tests/test_secrets.py tests/test_clashx_removed.py tests/test_sources.py -q
record_note "> 说明：真实信源审计与基准为**手动执行**的重活，不放进 gate 脚本；"
record_note "> 结果见 docs/evidence/live-source-audit.json 与 docs/evidence/benchmark-results.json。"

record_note "## 8. 真实网络与基准"
record_note "> 真实 92 源审计：见 \`docs/evidence/live-source-audit.json\`（含 baseline_sha 与逐源状态）。"
record_note "> 基准与故障注入：见 \`docs/evidence/benchmark-results.json\`。"
record_note "> 两者均在本地真实执行，**不属于 CI 必需检查**（第三方站点不可控）。"

echo >> "$OUT"
if [ "$FAIL" -eq 0 ]; then
  echo "**结论：全部已执行项 PASS。**" >> "$OUT"; echo "gate result: PASS"
else
  echo "**结论：存在未通过项，见上方 ❌。**" >> "$OUT"; echo "gate result: FAIL"
fi
exit "$FAIL"
