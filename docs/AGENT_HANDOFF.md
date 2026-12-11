# AGENT_HANDOFF

> 给"从零开始接手本仓库"的 Agent。读完这一份即可开始工作，无需历史对话。
> 若你只读一节，读 §2 与 §9。

---

## 1. 这是什么

`BlogFeeds-Ecosystem`：抓取 **92 个独立技术博客**的 RSS，每天生成每源摘要
（`{blog}/Daily/summary_{date}.md`）、合并产物（`combined_raw_{date}.md`）
与索引（`index.json`）。当前处于 **Phase 0 完成**状态。

**唯一事实来源是磁盘上的 Markdown/JSON 文件**，没有数据库。

---

## 2. 五分钟上手

```bash
cd BlogFeeds-Ecosystem
uv sync --extra dev                  # 安装锁定依赖（含 pytest/ruff/mypy）
.venv/bin/python feed.py --version   # 冒烟
.venv/bin/python feed.py --help
.venv/bin/python -m pytest -q        # 期望 109 passed，全离线
```

常用命令
```bash
.venv/bin/ruff check .               # 必须 0 error
.venv/bin/ruff format --check .      # 必须无 diff（改动后先 `ruff format .`）
.venv/bin/mypy                       # 必须 Success
.venv/bin/python feed.py --list-sources
.venv/bin/python feed.py --list-fetchers
.venv/bin/python feed.py --date 2026-06-19            # 全量抓取（需要网络）
.venv/bin/python feed.py --build-raw --date 2026-06-19 # 只重建派生文件（离线）
.venv/bin/python scripts/reproduce_p0.py             # P0 缺陷探针，期望全部 ABSENT
.venv/bin/python scripts/mutation_check.py           # 变异验证，期望 9/9
bash scripts/verify_p0.sh                            # 完整验收（加 --clean 跑全新环境）
```

---

## 3. 代码地图（按"你会改什么"组织）

| 我要… | 改这里 |
|-------|--------|
| 加/改 fetcher 策略 | `src/blogfeeds/fetchers/*.py` + `fetchers/__init__.py` 导入注册 |
| 改抓取判定（什么算成功） | `src/blogfeeds/feedparse.py`（**唯一**判定处） |
| 改单个 fetcher 的传输方式 | `src/blogfeeds/curl_transport.py`、`fetchers/direct.py` |
| 加配置项 | `src/blogfeeds/config.py`（`ENV_VARS` + `Settings`）+ `.env.example` |
| 改 CLI 参数/退出码 | `src/blogfeeds/cli.py` + `src/blogfeeds/errors.py` |
| 改 summary/combined/index 格式 | `storage.py` / `combined.py` / `index.py`，**并同步 `docs/DATA_MODEL.md`** |
| 加信源 | 建 `{folder}/index.md` + 更新 `feeds.opml` + 更新清单指纹（见 §5） |
| 加测试 | `tests/`，fixture 在 `tests/conftest.py` |

依赖方向：`models,errors` ← `config,log,storage,feedparse,curl_transport` ← `fetcher(s)` ← `registry,core,combined,index` ← `cli`。
**禁止反向依赖**；`models`/`errors` 不得导入项目内其他模块。

---

## 4. 不可违反的约定

1. **`feed.py` 必须保持为可用入口**（`python3 feed.py` 是文档中的主用法）。
2. **不得删除 92 个 `{blog}/crawler.py`、`index.md`、`Daily/*.md`、`feeds.opml`。**
3. **判定"成功/失败"只能通过 `FetchStatus`**，禁止再引入 `len(content) > N` 之类的启发式。
4. **所有 fetcher 必须用统一构造签名** `(settings=..., session=...)`，判定走 `evaluate_response()`。
5. **`run_date` 必须显式贯穿**，禁止任何模块级"导入时求值的时间常量"。
6. **写受版本控制的产物必须原子写**（`storage.atomic_write_text`），且空数据不得覆盖历史。
7. **凭据只能来自环境变量**，新增配置项必须同时进 `.env.example`（有测试守着）。
8. **改数据格式必须同时更新 `docs/DATA_MODEL.md` 与相关测试**。
9. 中文注释保留（业务关键逻辑），不要为了"统一英文"删掉它们。

---

## 5. 怎么加一个信源（容易漏的一步）

```bash
mkdir -p example.com
printf '# example.com\n\n- **RSS URL**: https://example.com/feed.xml\n- **Website**: https://example.com\n' > example.com/index.md
# 同时把 <outline ... xmlUrl="https://example.com/feed.xml" .../> 加进 feeds.opml
.venv/bin/python -m pytest tests/test_registry_inventory.py -q   # 会失败：指纹变了
```
失败是**故意的**：更新 `tests/test_registry_inventory.py` 里的
`EXPECTED_SOURCE_COUNT` 与 `EXPECTED_SOURCES_DIGEST`（脚本里打印的 hash），
并在 `docs/DATA_MODEL.md` §0 同步新指纹。这样"悄悄少了一个源"永远会被发现。

计算指纹：
```bash
PYTHONPATH=src .venv/bin/python -c "
import hashlib
from blogfeeds.registry import all_sources
p = ''.join('%s\t%s\n' % (s.folder, s.rss_url) for s in all_sources())
print(len(all_sources()), hashlib.sha256(p.encode()).hexdigest())"
```

---

## 6. 验证工作是否真的完成（不要只看测试通过）

```bash
bash scripts/verify_p0.sh            # 逐条记录真实退出码 → docs/evidence/gate-commands.md
.venv/bin/python scripts/reproduce_p0.py   # 期望 "全部 P0 缺陷 ABSENT"，exit 0
.venv/bin/python scripts/mutation_check.py # 期望 "9/9"，exit 0
gitleaks dir . --config .gitleaks.toml --redact --exit-code 1   # 期望 exit 0
```
**禁止**在没有实际运行的情况下声称某项通过（见 `.pi` 会话约定：
evidence before assertions）。未运行的项写 **NOT RUN**。

---

## 7. 当前已知限制（不要重复踩）

| 限制 | 影响 | 归属阶段 |
|------|------|----------|
| 真实网络抓取**从未验证** | 92 个真实站点的成功率未知；GFW/限流行为未知 | P1 |
| `node_rotate` 覆盖率 42% | 需要真实 ClashX；只测了配置缺失与命令构造 | P1 |
| 逐源串行 | 全量慢 | P1 |
| 无重试/退避 | 瞬时失败直接记 FAIL | P1 |
| `rsshub` / `html_parse` 未实现 | 这两类站点不可达 | P2 |
| 凭据未轮换、历史含旧 secret | 公开仓库泄露面 | **人工立即处理** |
| CI 未在 GitHub 上实际运行过 | YAML 未经 Actions 解析 | 推送后确认 |

完整清单见 `docs/gotchas.md`（21 条）与 `docs/phases/P0.md` §5。

---

## 8. 安全红线

* 不要把任何真实凭据写进代码、文档、测试、提交信息、日志、PR 描述。
* 需要凭据时：`.env`（已被 `.gitignore`）→ 环境变量 → `Settings`。
* 提交前跑 `gitleaks protect --staged --config .gitleaks.toml`。
* 若发现新泄露：按 `docs/SECURITY_MODEL.md` §4.1 处理，**先轮换，再考虑改写历史**。

---

## 9. 你现在应该做什么（按状态选择）

**如果上一个阶段刚交付**：
1. `git log --oneline -6` 看清最后几个提交；
2. `bash scripts/verify_p0.sh` 确认基线仍然绿；
3. 读 `docs/ROADMAP.md` 的下一阶段目标。

**如果被要求进入 P1（并发/重试）**：
1. 先读 `docs/ARCHITECTURE.md` §3（D-1/D-7）与 `docs/ROADMAP.md` Phase 1；
2. 保持 `RunReport.outcomes` 顺序稳定、产物逐字节一致（这是 Phase 1 的 exit gate）；
3. 真实网络验证要在有代理的环境跑，并**记录成功率基线**。

**如果被要求"修一个 bug"**：
1. 先在 `scripts/reproduce_p0.py` 或新测试里**复现**（红）；
2. 再改代码（绿）；
3. 最后在 `scripts/mutation_check.py` 加一条变异，证明测试能抓住它。

---

## 10. 关键文件速查

| 文件 | 作用 |
|------|------|
| `docs/phases/P0.md` | Phase 0 交付报告（缺陷表、DoD 核对、剩余风险） |
| `docs/DATA_MODEL.md` | 所有数据契约（改格式必读） |
| `docs/ARCHITECTURE.md` | 分层、依赖方向、7 个关键设计决策 |
| `docs/gotchas.md` | 21 条已知陷阱 |
| `docs/SECURITY_MODEL.md` | 资产、威胁模型、凭据泄露处置 |
| `docs/evidence/` | 真实命令与退出码（before/after/变异/gate） |
| `docs/pr/` | 4 个 PR 的完整描述与回滚方案 |
| `scripts/verify_p0.sh` | 一键验收，生成 `docs/evidence/gate-commands.md` |
