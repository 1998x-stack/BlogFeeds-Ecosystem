#!/usr/bin/env bash
# P2-B.0 Gate G2-B0 验证脚本
#
# 逐条执行验收命令，把 **真实命令 + 真实退出码 + 结果摘要** 写入
# docs/evidence/P2/critical-hardening-gate.md。任一已执行项失败 -> 末尾 `gate result: FAIL`。
#
# 用法: bash scripts/verify_p2b0.sh
#   GH_RUN_ID=<run id>  额外用 `gh run view` 查一次 CI 结论（不传就写 NOT RUN，不猜）
#
# 计划任务：docs/superpowers/plans/2026-12-11-p2b0-critical-hardening.md → Task 5。
# 脚本名按本次任务指派为 verify_p2b0.sh（计划正文写作 verify_g2b0.sh，内容即下面这些项）。

set -uo pipefail
cd "$(dirname "$0")/.."
REPO="$(pwd)"
OUT="docs/evidence/P2/critical-hardening-gate.md"
MIGRATIONS="src/blogfeeds/storage/migrations"
#: 计划 Global Constraints 钉住的基线字节（与 tests/test_p2b0_gate.py 同一常量）
BASELINE_SHA256="c4665dbffc29889eea604accb7ecb41e3cc35a7757d32e099d27f245cb22d7a5"
GH_RUN_ID="${GH_RUN_ID:-}"

FAIL=0
RESULTS=()
: > /tmp/p2b0-gate.log

record_result() {
  # $1 = OK/FAIL, $2 = 描述, $3 = 退出码
  RESULTS+=("$1|$2|$3")
  printf '[%s] %-56s exit=%s\n' "$1" "$2" "$3" | tee -a /tmp/p2b0-gate.log
}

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
  if [ "$rc" -ne 0 ]; then FAIL=1; record_result FAIL "$desc" "$rc"
  else record_result OK "$desc" "$rc"; fi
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
    record_result FAIL "$desc" "$rc"
  else
    record_result OK "$desc" "$rc"
  fi
}

record_min() {
  # $1 = 最少通过条数（"只收集不执行"会在这里露出来）, $2 = 描述, 其余 = 命令
  local want="$1"; local desc="$2"; shift 2
  local out rc passed
  out="$("$@" 2>&1)"
  rc=$?
  passed="$(printf '%s\n' "$out" | grep -oE '[0-9]+ passed' | tail -n 1 | cut -d' ' -f1)"
  [ -z "$passed" ] && passed=0
  {
    echo "### ${desc}（期望 exit=0 且 passed ≥ ${want}）"
    echo
    echo '```bash'
    echo "\$ $*"
    echo '```'
    echo
    echo '```text'
    echo "$out" | tail -n 8
    echo '```'
    echo
    echo "**exit code: ${rc}，passed: ${passed}（下限 ${want}）**"
    echo
  } >> "$OUT"
  if [ "$rc" -ne 0 ] || [ "$passed" -lt "$want" ]; then
    echo "> ❌ 未通过项（模块必须被真正执行：exit=0 且 passed ≥ ${want}）" >> "$OUT"; echo >> "$OUT"; FAIL=1
    record_result FAIL "$desc" "$rc"
  else
    record_result OK "$desc" "$rc"
  fi
}

record_output() {
  # $1 = 输出里必须出现的固定串, $2 = 描述, 其余 = 命令
  local needle="$1"; local desc="$2"; shift 2
  local out rc
  out="$("$@" 2>&1)"
  rc=$?
  {
    echo "### ${desc}（输出必须含 \`${needle}\`）"
    echo
    echo '```bash'
    echo "\$ $*"
    echo '```'
    echo
    echo '```text'
    echo "$out" | tail -n 6
    echo '```'
    echo
    echo "**exit code: ${rc}**"
    echo
  } >> "$OUT"
  if [ "$rc" -ne 0 ] || ! printf '%s' "$out" | grep -qF "$needle"; then
    echo "> ❌ 未通过（退出码 ${rc}，输出缺少 \`${needle}\`）" >> "$OUT"; echo >> "$OUT"; FAIL=1
    record_result FAIL "$desc" "$rc"
  else
    record_result OK "$desc" "$rc"
  fi
}

record_note() { { echo "$1"; echo; } >> "$OUT"; }

{
  echo "# P2-B.0 Gate G2-B0 执行记录"
  echo
  echo "> 由 \`scripts/verify_p2b0.sh\` 生成；未执行项标注 NOT RUN，不做推断。"
  echo "> 本文件是**机器输出**，结论与解释在 \`docs/evidence/P2/critical-hardening.md\` §「Gate G2-B0」。"
  echo
  echo "| 项 | 值 |"
  echo "|---|---|"
  echo "| 采集时间 (UTC) | $(date -u +%Y-%m-%dT%H:%M:%SZ) |"
  echo "| 分支 | $(git rev-parse --abbrev-ref HEAD) |"
  echo "| HEAD | \`$(git rev-parse HEAD)\` |"
  echo "| P2-B.0 基线 | \`b0ba036e39501f81f66b45ba93aeac9345536d80\`（四个加固修复的最后一个提交） |"
  echo "| 工作树 | $([ -z "$(git status --porcelain)" ] && echo clean || echo dirty) |"
  echo "| 迁移目录 | \`$(ls "$MIGRATIONS" | paste -sd', ' -)\` |"
  echo "| OS | $(uname -srm) |"
  echo "| Python | $(./.venv/bin/python -V 2>&1) |"
  echo
  echo "> 门禁规则：**G2-B0 未 PASS → P2-B 不启用 HTML 正文提取**（P2-B Task 4 / 5 / 7 不得开始，"
  echo "> \`fetch\` 不得接入 \`--extract\`）。"
  echo
} > "$OUT"

record_note "## 1. 四个加固缺陷的回归套件（必须真正执行，不是只收集）"
record_min 14 "pytest BF-DB-001 迁移原子性" ./.venv/bin/python -m pytest tests/test_migration_atomicity.py -q
record_min 30 "pytest G36/G38 DNS 绑定与代理裁定" ./.venv/bin/python -m pytest tests/test_dns_binding.py -q
record_min 13 "pytest BF-ID-001 身份冲突" ./.venv/bin/python -m pytest tests/test_identity_conflict.py -q
record_min 14 "pytest BF-RUN-001 入库恢复" ./.venv/bin/python -m pytest tests/test_run_recovery.py -q

record_note "## 2. 全量测试与静态检查"
record "pytest 全量（基线 421 + 本阶段新增）" ./.venv/bin/python -m pytest -q
record_min 10 "pytest Gate 结构断言（tests/test_p2b0_gate.py）" ./.venv/bin/python -m pytest tests/test_p2b0_gate.py -q
record "ruff check" ./.venv/bin/ruff check .
record "ruff format --check" ./.venv/bin/ruff format --check .
record "mypy (strict)" ./.venv/bin/mypy

record_note "## 3. P0 缺陷探针与变异验证"
record_output "PRESENT=0  ABSENT=10" "P0 缺陷探针（10/10 ABSENT）" ./.venv/bin/python scripts/reproduce_p0.py
record_output "变异验证通过：9 项" "P0 变异验证（9/9）" ./.venv/bin/python scripts/mutation_check.py

record_note "## 4. 迁移编号 = 0001 + 0002 + 0003 + 0004（当前已交付迁移）"
record_note "> **为什么断言变了**：P2-B.0 阶段断言的是\"本阶段未新增迁移编号\"（目录只有 \`0001_initial.sql\`）。"
record_note "> P2-B Task 3 合法拥有 \`0002_article_content.sql\`（正文/质量/提取审计 + 冲突表 + legacy 账本），"
record_note "> P2-C Task1/11 新增 0003/0004，所以当前断言是\"0001 + 0002 + 0003 + 0004\"。0001 的字节仍由下面的 sha256 锁住，阶段边界没有被放宽："
record_note "> P2-B.0 依然没有改 0001，也没有在 P2-B.0 里新增任何迁移。"
record "迁移目录为 0001_initial.sql + 0002_article_content.sql + 0003_jobs_and_fts.sql + 0004_content_snapshots.sql" bash -c "
  files=\$(cd '$MIGRATIONS' && ls [0-9][0-9][0-9][0-9]_*.sql)
  echo \"\$files\"
  expected=\$(printf '0001_initial.sql\\n0002_article_content.sql\\n0003_jobs_and_fts.sql\\n0004_content_snapshots.sql')
  test \"\$files\" = \"\$expected\"
"
record "0001_initial.sql 字节未改（sha256）" bash -c "
  actual=\$(shasum -a 256 '$MIGRATIONS/0001_initial.sql' | cut -d' ' -f1)
  echo \"actual   = \$actual\"
  echo \"expected = $BASELINE_SHA256\"
  test \"\$actual\" = '$BASELINE_SHA256'
"
record "全新库 applied_versions()==[1, 2, 3, 4] 且 schema_migrations 只有 version/applied_at/checksum 三列" bash -c '
  ./.venv/bin/python - <<"PY"
import tempfile
from pathlib import Path

from blogfeeds.storage import Database

db = Database(Path(tempfile.mkdtemp()) / "gate.db")
print("migrate() ->", db.migrate())
print("applied_versions() ->", db.applied_versions())
columns = [row[1] for row in db.conn.execute("PRAGMA table_info(schema_migrations)")]
print("schema_migrations ->", columns)
print("verify_applied_migrations() ->", db.verify_applied_migrations())
assert db.applied_versions() == [1, 2, 3, 4], db.applied_versions()
assert columns == ["version", "applied_at", "checksum"], columns
assert db.verify_applied_migrations() == [1, 2, 3, 4]
db.close()
PY
'
record "全新库 integrity_check()==ok 且 foreign_key_check()==[]" bash -c '
  ./.venv/bin/python - <<"PY"
import tempfile
from pathlib import Path

from blogfeeds.storage import Database

db = Database(Path(tempfile.mkdtemp()) / "gate.db")
db.migrate()
print("integrity_check() ->", db.integrity_check())
print("foreign_key_check() ->", db.foreign_key_check())
assert db.integrity_check() == "ok"
assert db.foreign_key_check() == []
db.close()
PY
'

record_note "## 5. 安全"
record "gitleaks（工作树）" gitleaks dir . --config .gitleaks.toml --redact --no-banner --exit-code 1

record_note "## 6. CI"
if [ -n "$GH_RUN_ID" ]; then
  record "gh run view ${GH_RUN_ID}" gh run view "$GH_RUN_ID" --json status,conclusion,headSha,workflowName --jq '.'
else
  record_note "> NOT RUN：未提供 \`GH_RUN_ID\`。本地门禁与 CI 是两个独立事实（gotchas G43），"
  record_note "> 本地全绿不能推导 CI 绿；CI 结论见 \`docs/evidence/ci-run.md\`，没有 Run ID 就写 NOT RUN。"
  record_result NOT-RUN "CI（gh run view，未提供 GH_RUN_ID）" "-"
fi

{
  echo "## 7. 逐项结果"
  echo
  echo "| 结果 | 项 | 退出码 |"
  echo "|---|---|---|"
  for line in "${RESULTS[@]}"; do
    IFS='|' read -r status desc rc <<< "$line"
    echo "| ${status} | ${desc} | ${rc} |"
  done
  echo
} >> "$OUT"

echo >> "$OUT"
if [ "$FAIL" -eq 0 ]; then
  echo "**结论：全部已执行项 PASS（CI 项按上表 NOT RUN 计）。**" >> "$OUT"
  echo "gate result: PASS"
else
  echo "**结论：存在未通过项，见上方 ❌。**" >> "$OUT"
  echo "gate result: FAIL"
fi
exit "$FAIL"
