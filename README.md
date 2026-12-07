# Agent Phase 1 (v10.7 任务执行合同 + 证据闸门版)

模式：Muse 当大脑（多仓库 GitHub 深度参考 + 前沿工程架构选型 + 语义精排选技 + 独立挑刺精修）+ 本地 Python CLI 确定性底座。
无外部模型 API Key，零新增 pip 依赖（仅 `pydantic` + `pytest`），完全保留 2026-11-30 无本地护栏决策；明确不跟风重型 MCP/ACP 协议重写、OS 级重型沙箱与长期自主心跳。


## v10.7 增量升级（2026-12-06 本机合并）

1. **任务执行合同（`app/contract.py`）**：复杂任务开工生成 `logs/contract_<run_id>.json`。核心/交付技能、领域路由、记忆、本地选技、逐维度 GitHub、蓝图、方向锁、安全网、仓库地图、编排、独立评审、验收、视觉感知、硬断言、上下文防爆窗、流水线和复盘统一走状态机；候选、简报、清单和命令调用不算完成，事件带 SHA-256 哈希链。
2. **技能真进入执行**：开工用领域加混合向量召回 25 条候选，`contract select-skills` 语义精排 0–3 条并返回真实 `SKILL.md` 全文、路径和哈希；每条选中技能还须记录应用规则、验证证据和 useful/mismatch 反馈。目录摘要标 `summary_only`，不能冒充完整技能。`ship-content` 在内容/混合任务中真加载。
3. **GitHub 逐维度证据**：生态 CLI 对每个维度单独检索并给候选打维度标签；合同要求连接器复核后逐维度记录采用、淘汰或无匹配，采用必须有 README/tree/manifest 解剖、核心机制、落地位置和对照结果。
4. **交付闸门与自动复盘**：`submit` 对合同任务检查全部证据项，缺项直接拦截；其他项通过后自动运行 `reflect`、落盘报告/Playbook、记录经验与反馈/合并决定，再完成合同。旧无合同任务保留兼容闸门。
5. **工具证据自动入合同**：蓝图、方向锁、verify、audit、verifier、repomap、patch、shadow、ctx 等带 run_id 执行时自动推进对应要求；`autopilot see` 只标截图已捕获，仍须查看后记录 `viewed=true`。流水线阶段须有真实产物，编排节点 done 须有实际 agent_id 与存在产物。
6. **审计看守阶段核查**：文件修改须有修改前已满足领域、选技、蓝图、方向锁和安全网阶段的合同覆盖；事后补开任务不能覆盖先前修改。宿主层外仍不能物理阻止第一次写文件。

## v10.5 增量升级（2026-12-03 本机合并）

1. **本地+GitHub 并行同台找技能（`skill auto-find`）**：默认本地混合向量与 GitHub 高星雷达并行（ThreadPoolExecutor），返回 `unified_shortlist` 同台对比 + `selection_instruction`（不偏袒本地）；`--local-only` 只查本地；`orch dispatch` 逐节点固定本地-only 防烧 GitHub 匿名限额。`--auto-install` 现真走 `install_github_skill`（安全审查不过跳过、覆写留 `.bak`）。
2. **向量百倍加速（`app/vector_index.py`）**：numpy 矩阵乘法 `M @ q` + 内存缓存（缓存键含 WAL sidecar）；无 numpy 时 `candidate_names` 预过滤纯 Python 扫描。本地修复全保留：fastembed 模型名/持久缓存/归一化/e5 前缀条件、WAL+busy_timeout、`(skill_key, backend)` 复合主键迁移、逐批提交——包内版会回退这些，未盲目覆盖。
3. **只读宿主记忆桥（`app/memory_bridge.py` + `memory bridge`）**：只读摘录 `~/MEMORY.md`/`~/USER.md`/`~/IDENTITY.md`/`~/CLAUDE.md`（或 `AGENT_EXTERNAL_MEMORY_FILES`），已接进 `memory context` 的 `context_text` 并附 `external_memory_bridge` 字段，绝不回写宿主文件。
4. 本机合并修复：`cli.py` 重新修复 `github_mod` 别名；`skills.py` 外部雷达改接真实 `scout_github_solutions`（包内 `scout_repos` 不存在）、`--auto-install` 改对 `custom_dir` 参数（包内 `dest_root` 不存在）；包未把记忆桥接进 `build_context`，本机补接线；v10.3/v10.4 旧 auto-find 测试加 `--local-only` 隔离网络。

## v10.4 增量升级（2026-12-03 本机合并）

1. **混合向量检索（`app/vector_index.py` + `skill vector-index`）**：技能池增量向量索引存 `logs/skill_vectors.db`（SHA-256 指纹跳过未变技能，`(skill_key, backend)` 复合主键、双后端共存）；后端自动选择 `fastembed` → `sentence_transformers` → 内置零依赖 `builtin_ngram`。2026-12-03 已装 `fastembed` 0.9.1 并建神经向量索引（模型 `sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2`，384 维，缓存 `logs/fastembed_cache/`；手册原写的 `intfloat/multilingual-e5-small` fastembed 不支持、已纠正）。`skill recall` 默认 Hybrid RRF 融合 BM25/关键词与向量相似度。卸载 fastembed 即回退内置引擎（builtin 向量行保留）。
2. **精确优先找技能（`skill auto-find`）**：先用原词精确查询、不足才用领域宽查询补位（修「液态玻璃」被宽查询稀释）；返回 `local_confidence`（high/medium/low），`--allow-external` 时走外部技能雷达搜 GitHub 高星 `SKILL.md`/竞品仓。注意 `--auto-install` 目前未真正安装（`installed_external` 恒为空），不得当已实现。
3. 本机保留既有修复、未盲目覆盖：包内 `github_skills.py` 与 `tests/test_upgrades_v10_3.py` 会回退 benchmark 接线与测试隔离、整份未采用；`cli.py` 重新修复 `github_mod` 别名错误；`skills.py` 外部雷达改接真实 `scout_github_solutions`；v10.4 测试补全隔离环境变量。

## v10.3 增量升级（2026-12-03 本机合并）

1. **全自动找技能（`skill auto-find`）**：中英双语同义扩展 + 领域加权 + 历史好差评权重，不再写死技能映射；本地三层库无高分匹配时返回 `fallback_to_github=true`，转 `github benchmark` 找高星竞品方案。`skill recall` 新增 `--domain` 领域加权。
2. **满配专家团队（`orch dispatch`）**：派发时自动为每个专家节点找技能并注入方向文件与共享契约（`--no-auto-skills` 可关）。
3. 本机保留 v10.2 时修复的 benchmark 接线（包内 `github_skills.py`/`cli.py` 仍含旧别名错误，未盲目覆盖、已重新修复）。

## v10.2 增量升级（2026-12-03 本机合并，含 v10/v10.1/v10.2）

1. **精准领域识别（`app/domain_router.py` + `domain classify`）**：文本信号 + 否定词过滤 + 项目目录文件特征识别领域，联动 `skill recall` / `github benchmark` / `orch pattern` / `verifier`；`ambiguous=true` 时先一句话确认、不瞎猜。
2. **通用 DAG（`orch pattern|waves`）**：`fanout|diamond|stage-gate` 模板自动展开并行施工图，`orch waves` 按波次推进。
3. **硬验收闭环（`app/verifier.py` + `verifier gate|checkpoint`）**：废除主观自打分，硬断言 FAIL 返回 rc=2 阻断交付，未测标 `UNVERIFIED`，回归自动 `shadow restore` 回退。
4. **流水线（`app/pipeline.py` + `pipeline init|status|advance`）**：按领域自动路由，`deliver` 前强制验收，收尾自动沉淀错题与 Playbook。
5. **记忆隔离深化**：`structured_facts` 复合主键 `(key, scope)`（同名键可跨项目共存），`memory check-md` 体检全局 MEMORY.md 是否混入单项目风格（关键词启发式，命中需人工判断）；真实库已迁移、零丢失。
6. **GitHub 基准（`github benchmark`）**：高星参考仓基准摘要。`AGENTS.md` 追加 v10.2 硬规则且保留 v9.1 方向锁定章节，旧 100 分 rubric 自打分表述已改为硬验收清单。

## v9.1 增量升级（2026-12-03 本机合并）

1. **记忆作用域隔离（`scope`）**：`structured_facts` 与 `semantic_memories` 新增 `scope` 列（默认 `global`，单项目偏好标 `project:<项目名>`）；`memory context` / `learn context` 仅拉取 `global` + 当前项目，旧库自动迁移、零数据丢失。
2. **方向锁（`direction lock`）**：`direction lock <run_id> "<已定体裁与风格>" --project-scope project:<slug>` 开工锁定；未经确认擅自改方向被代码层拒绝（`direction_locked`），确认后带 `--force` 才允许切换并记审计。
3. **AGENTS.md 硬规则**：追加「方向锁定与跨项目偏好隔离（Pivot Gate）」，本机原有章节全部保留。

## v9 核心升级（吸收 5 家 GitHub 头部竞品精粹，2026-12-03 本机合并）

1. **PageRank 引用图谱代码地图（`app/repomap.py`，借鉴 Aider）**：解析 Python AST 与 TS/JS import/符号引用边，纯 Python Personalized PageRank（`--focus` 焦点 5x 加权）+ `--max-chars` 预算裁切。
2. **`patch apply` + `shadow` 影子 Git 快照（`app/patch_tool.py` 新增，借鉴 Codex CLI & Gemini CLI）**：上下文锚点局部补丁，缺失/多处命中直接拒绝、写入前静默备份；影子快照存 `logs/shadow_git/`，不污染真实 `.git`，支持 snapshot/log/diff/restore。
3. **大输出 FTS5 防爆窗（`app/context_guard.py` 新增，借鉴 Continuous-Claude-v3）**：`ctx capture` 将超 4KB 日志分块入 `logs/context_blobs.db`，只回首尾预览+报错行+`blob_id`，`ctx search/get/list` 精准抽行。
4. **记忆时序失效链（`app/memory.py`，借鉴 Graphiti）**：`fact set` 更新同名键自动归档旧值到 `fact_history`（valid_from/invalidated_at/superseded_by），`memory fact history <key>` 溯源；`memory semantic supersede <旧id> "<新表述>"` 标失效移出活跃检索、历史保留。旧库自动迁移。
5. **感知诚实修正 + 四维对抗评审（`app/perception.py` + `app/autopilot.py`）**：`~/.cache/ms-playwright` 回退正式合入（本机另保留 `chrome-headless-shell-linux64` 布局 pattern，v9 原版漏了它）；chromium-cli 模式未测量的 `overflow_detected` 改为 `null` + `measured_runtime_signals` 标志；新增 `autopilot review <目录>` 生成 `ADVERSARIAL_REVIEW.md`。
6. v9 包刻意不含 `passthrough.py`/`skills.py`/`github_skills.py`，本机三处已实测修复（passthrough replace 回退、skill pick peak≥min_score、skill install 同名备份）未被回退。

## v8 核心突破（保留）（补齐通用智能体 3 大关键能力，排除长期自主心跳）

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
4. v6 一步到位包已含 v2–v6；现行版本为 v10.5（见上）。

## 常用命令总表（v9）

```bash
cd ~/workspace/agent-phase1 && .venv/bin/python -m app.cli <命令>

# 5 阶段前沿工程全自动流水线
autopilot start --task "..." [--project-dir <目录>] [--target-path <目标>] [--direction "..."]
contract status|gate <run_id>
contract select-skills <run_id> '<json>'
contract advance <run_id> <requirement_id> <status> '<evidence-json>' 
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

# v9 竞品精粹
repomap build <项目目录> [--focus f1,f2] [--max-chars 8000]
patch apply --patch-file <文件> | --json '<...>' [--dry-run]
shadow snapshot|log|diff|restore <目录>
ctx capture|search|get|list
memory fact history <key> / memory semantic supersede <旧id> "<新表述>"
autopilot review <目录> [--run <run_id>]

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
