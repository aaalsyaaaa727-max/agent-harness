# Agent Phase 1 (v8 通用智能体内核完全体版)

模式：Muse 当大脑（多仓库 GitHub 深度参考 + 前沿工程架构选型 + 语义精排选技 + 独立挑刺精修）+ 本地 Python CLI 确定性底座。
无外部模型 API Key，零新增 pip 依赖（仅 `pydantic` + `pytest`），完全保留 2026-11-30 无本地护栏决策。

## v8 核心突破（补齐通用智能体 3 大关键能力，排除长期自主心跳）

1. **动态任务图与多专家协同深度升级（`app/orchestrator.py`）**：
   - **上游上下文自动注入**：`orch dispatch` 自动把已完工上游节点的 `artifacts` 与 `notes` 注入下游节点的 `private_brief.upstream_outputs`，彻底打通多专家接力交接；
   - **运行中路径冲突校验**：`owned_paths` 不仅检查同批就绪节点，还校验与当前 `running` 节点的路径重叠；
   - **有界重试策略**：`orch retry <run_id> <node_id>` 支持按 `max_retries` 重置失败节点并记录重试备注，超限自动报 `retry_exhausted`；
   - **汇聚栅栏与真实 Git Worktree 自动合并清理**：`orch join <run_id> --repo-dir <仓> --merge --cleanup --verify-cmd "<命令>"` 实现 LangGraph `defer` 风格的汇聚点——未全部完工拒绝合并，完工后逐个 `--no-ff` 合并专家分支（遇冲突自动 `git merge --abort` 保护主分支）、移除临时 Worktree/分支并运行集成测试；
   - **全局状态面板**：`orch status <run_id>` 一屏输出所有节点状态、依赖、分支与快照。
2. **环境感知引擎（`app/perception.py` + `autopilot see`）**：
   - 支持本地 `.html`、构建目录（如 `dist/`）或实时 URL；本地目标自动启动临时 `127.0.0.1` 静态 HTTP 服务（确保 ES Module / Draco WASM / IndexedDB 正常工作）；
   - 按优先级自动探测无头引擎：`playwright.sync_api`（桌面 1280×800 + 手机 390×844 截屏 + Console Error + PageError + Failed Requests + 横向溢出检测）→ 系统 Chromium CLI 截屏降级 → 优雅 `unavailable` 降级，结果落盘 `perception_report.json`。
3. **记忆与知识升维（`app/memory.py` + `memory consolidate`）**：
   - 基于 Python 内置 SQLite FTS5 建立 `semantic_fts` 与 `lessons_fts` 虚拟表，配合中文 2-gram + 英文词元分词实现 BM25 相关性排序（旧库首次连接自动回填索引，环境不支持 FTS5 时自动无感降级）；
   - 新增 `memory consolidate`（默认 dry-run 预览，加 `--apply` 落盘）：自动清理过期语义记忆、合并高相似冗余记忆（保留并集 `source_run_ids` 与最高 `confidence`）并去重同领域重复错题。
4. **一步到位**：v8 完整包含 v2–v8 全部升级（v7 的 repomap/refine/reflect 一并落地），覆盖部署后直接生效。

## v6 核心突破（保留）（释放创造力 + 告别简陋单文件 + 多仓库深度借鉴）

1. **解除单文件束缚，拥抱现代前沿工程架构（`AGENTS.md` + `skills/flagship-craft/SKILL.md`）**：
   - 彻底移除旧版“不为 R3F/Motion 搭 React”的限制；默认按完整现代多文件工程项目构建（拒绝简陋单文件玩具，除非用户明确指定）。
   - 3D/空间/图形应用优先采用 **Three.js + WebGL + React + TypeScript + Vite + React Three Fiber + Drei + GLTF/GLB + PBR + HDRI + Web Workers + IndexedDB**（若 Babylon.js 更合适可统一采用 Babylon.js），且不限于这 10 项，鼓励主动探索各领域更前沿开源生态。
2. **GitHub 多仓库深度解剖引擎（`app/github_skills.py`：`github scout` + `github inspect`）**：
   - `github scout "<英文查询>" --min-stars 100 --limit 5`：一次发现多个不同方向的高星成熟参考项目；
   - `github inspect <owner/repo>`：深度拉取参考仓库的 **`package.json`/`pyproject.toml` 真实技术栈、`src/`/`app/` 二级模块分层与 4,000 字 README 架构精华**，让 Muse 真正完整参考 2–3 个成熟项目后再融合创新，而不是拍脑袋写。
3. **只守客观工程底线，不拿死规则捆住创造力（`app/quality_audit.py` + `autopilot blueprint`）**：
   - 放宽审计器中偏主观的布局规则为非阻塞提示，只对真代码 Bug（如 Canvas 裸 RGB 语法错）和成片 AI 说明书废话硬阻断；
   - `autopilot blueprint` 支持记录 `tech_stack_and_architecture` 与 `github_deep_refs`，拒绝敷衍简短提示词；
   - 严禁同一上下文假自评：交付前必跑 `autopilot verify`（真实 `npm run build` / `tsc` / `pytest`）+ 全新上下文独立 `reviewer` 挑出 ≥3 个真实短板并精修。
4. v6 一步到位包已含 v2–v6；现行版本为 v8（见上）。

## 常用命令总表（v8）

```bash
cd ~/workspace/agent-phase1 && .venv/bin/python -m app.cli <命令>

# 5 阶段前沿工程全自动流水线
autopilot start --task "..." [--auto-github --min-stars 50]
autopilot blueprint <run_id> '<json>' [--output-dir <项目目录>]
autopilot audit <路径> [--run <run_id>]
autopilot check <路径> [--run <run_id>]
autopilot verify <路径> [--test-cmd "pytest -q"] [--run <run_id>]

# 两阶段语义选技 + GitHub 多仓库深度参考/高星技能
skill recall "<q1|q2|q3>" --top 25 [--layer all|local|catalog]
skill pick "<任务>" [--max-pick 3] [--min-score 8.0]
github scout "<英文精准查询>" --min-stars 100 --limit 5
github inspect <owner/repo>
skill discover "<英文精准查询>" --min-stars 50 --raw-query
skill install <owner/repo> [--name <名>]
skill auto "<任务>" --min-stars 50
skill load <name> | promote <name> | run-ref <name> <file> | feedback <name> --useful|--mismatch | reindex

# v8 编排 / 感知 / 记忆升维 / 代码地图 / 精修 / 反思
orch init|status|dispatch [--worktree]|step|retry <run_id> <node_id>|add-node|join [--merge --cleanup --verify-cmd "..."]|rewind <run_id>
autopilot see <dist目录|.html|URL> [--run <run_id>]
memory consolidate [--apply]
repomap build <项目目录>
refine record|best <run_id>
reflect run <run_id> | reflect synthesize-skill <名> --from-run <run_id> --trigger "..."

# 日志治理
logs stats
logs prune --keep-days 14 --stale-active-days 7 [--apply]
```

## 环境

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python -m pytest tests/ -q
```

## 已拆：护栏层（2026-11-30 Learn 转向）

`app/guard.py` 与 `app/gate.py` 已删除；`call`/`submit` 不再拦截、不再锁定，只做 Pydantic 类型校验。保留静默备份（`logs/backups/<run_id>/`）+ `rollback` 与 traces/audit 记录；`handoff` 6 次上限保留。GitHub 技能安装覆写已有同名技能前会留 `SKILL.md.bak-<时间戳>` 备份。

## Eval 与未做（不冒充已做）

- 问答检索 24 条与技能检索 12 条基准在 `evals/`；技能基准是代表性夹具，不等于真实 4,091 条目录的人工标注准确率。
- `skill recall` 的语义精排由 Muse 大脑完成，Python 只做宽召回；100 分 rubric 打分也是 Muse/评审者判断，不是代码自动算出的客观分。
- GitHub 侦察/解剖/安装依赖本机网络与 GitHub API 限额（匿名或可选 `GITHUB_TOKEN`）；静态审查只拦已知危险模式，不保证第三方技能内容绝对安全。
- 本机合并保留三处已实测修正（v6/v8 原版均曾回退，合并时未覆盖 passthrough/skills/github_skills）：`passthrough` 的 replace 写入回退、`skill pick` 晚饭负样本阈值（peak≥min_score）、`skill install` 同名备份。
