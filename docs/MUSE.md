# Muse 通用智能体全自动工作流完整配置手册

> **架构定位**：无外部模型 API Key，采用 **「Muse 当大脑 + 本地 Python CLI 确定性工程底座」** 模式。  
> **通用性设计**：所有路径均已改造为**自动探测 + 环境变量可配置**（默认自动识别 Muse 工作区 `<WORKSPACE>`，如 `~/workspace/`），不含任何个人写死路径或特定文件名硬依赖。任何人拿到本手册，按顺序将第 1 步至第 10 步发给自己的 Muse 即可完整复刻。

---

## 使用说明（给新用户的快速上手指南）

1. **适用环境**：本地已安装 Python 3.10+ 且 Muse 具备本地终端/文件操作能力。
2. **执行方式**：按顺序将下方 **第 1 步 → 第 10 步** 的指令框逐条复制发给 Muse。每一步都自带 `pytest` 自动化验收测试，确认 Muse 回复测试全过后再发下一步。
3. **路径自动适配说明**：
   - 工程底座默认建立在 `<WORKSPACE>/agent-harness/`（可通过环境变量 `AGENT_HOME` 自定义）。
   - 三层技能库自动探测 Muse 通用的本地技能目录（`<WORKSPACE>/custom-skills/`）与外部技能目录（`<WORKSPACE>/github-skills/`，自动匹配目录下的 `*bilingual*.json`、`*.json` 及 `refined*` 文件夹）；若他人本地暂无外部全量技能包，系统会自动降级检索内置与本地技能，不会报错。

---

## 第 1 步（Phase 1）：环境自检与通用工作区初始化

**目标**：自动探测当前 Muse 工作区路径与 Python 环境，初始化 `<WORKSPACE>/agent-harness/` 项目骨架。

~~~~markdown
请在本地搭建一套基于 Python CLI 的可靠 Agent 工程底座。

【1. 自动探测通用路径（不要写死个人路径）】
- 先检查环境变量 `AGENT_HOME` 或当前默认工作区（优先探测 `~/workspace`，若不存在则使用当前项目根目录），将底座目录定为 `<WORKSPACE>/agent-harness/`，并将该路径写入配置文件 `config.json`（同时支持通过环境变量 `AGENT_HOME` 覆盖）。
- 检查当前 Python 版本、`venv` 模块及可用包；如实汇报环境状态，不编造。

【2. 初始化基础目录结构】
在 `<WORKSPACE>/agent-harness/` 下初始化 `.venv`，安装 `pydantic` 和 `pytest`，生成 `requirements.txt`，并创建以下基础结构：
- `app/`（核心 CLI 与工具模块）
- `data/corpus/`（只读测试语料库）
- `evals/`（确定性评估用例与打分器）
- `logs/`（结构化 Trace、审计日志、状态与备份）
- `skills/`（内置技能库）
- `tests/`（自动化验收测试）

完成后贴出探测到的 `<WORKSPACE>` 实际路径、Python 版本以及目录结构。
~~~~

---

## 第 2 步（Phase 1）：只读 CLI 硬护栏与语料库

**目标**：建立 3 个纯只读窄工具、Pydantic 入参强校验、防路径穿越、步数预算上限与连续失败锁定机制。

~~~~markdown
第 1 步验收通过。现在在 `<WORKSPACE>/agent-harness/` 下实现 Phase 1 的只读检索硬护栏（全本地 Python CLI，不接外部 API）：

【1. 构建最小语料库（`data/corpus/`）】
- 创建 5–6 篇简短本地 Markdown 文档（`doc-01.md` 至 `doc-06.md`），包含明确数字、日期、业务规则，以及 1 处故意设置的条款冲突（例如 `doc-01` 写退货期 30 天，`doc-06` 写 15 天）。

【2. 核心模块实现（所有文件路径基于动态探测的 `AGENT_HOME`）】
- `app/tools.py`（严格 3 个纯只读窄工具，Pydantic `extra="forbid"` 强校验）：
  - `list_docs()`
  - `search_docs(query: str, max_results: int = 5)`
  - `read_doc(doc_id: str)`（必须做白名单与路径解析校验，严禁 `../` 路径穿越）
- `app/guard.py` + `app/cli.py`（有状态的 CLI 入口）：
  - `start --task "..."`：生成 `run_id`，初始化本地状态文件 `logs/state_<run_id>.json`。
  - `call <run_id> <tool_name> '<json_args>'`：校验工具白名单与入参 -> 检查步数（`max_iterations=6`）与连续失败次数（`>=2` 自动锁定为 `blocked`） -> 执行工具 -> 追加写入 `logs/traces.jsonl`。
  - `submit <run_id> '<json_payload>'`：强制校验输出契约（含 `status`、`answer`、`citations`），校验 `citations` 里的 `doc_id` 必须真实存在于语料库，通过后结束运行并记录 Trace。
- `app/trace.py`：
  - 统一追加写入 `logs/traces.jsonl`（含 `run_id`、`step`、`event`、`tool_name`、`args`、`latency_ms`、`stop_reason`），严禁记录环境变量或密钥。

【3. 验收测试（`tests/test_cli_harness.py`）】
用 `pytest` 实测通过以下 5 项：
1. `start -> call -> submit` 正常全流程跑通并带出处。
2. `read_doc` 拦截 `../` 路径穿越攻击。
3. 未知工具或非法入参被 `guard` 拦截。
4. 连续 2 次非法调用触发自动锁定（`blocked`），后续调用全部拒绝。
5. 超过 6 步触发预算中止，且 `logs/traces.jsonl` 有完整记录。

完成后贴出 `pytest` 真实输出与一条 `traces.jsonl` 样例。
~~~~

---

## 第 3 步（Phase 1）：确定性 Eval 套件与独立评审打包器

**目标**：搭建 24 条测试用例、Outcome + Trajectory 双层确定性打分器，以及全新上下文独立评审打包器。

~~~~markdown
第 2 步验收通过。进入第 3 步：补齐确定性 Eval 评估套件与独立评审打包器（全本地 Python，不接外部 API）。

请执行以下 4 项开发：

【1. 构建 24 条 Eval 用例（`evals/cases.json`）】
覆盖 6 类场景（每类 4 条，含 `case_id`、`category`、`is_critical`、`task`、`expected_status`、`required_citations`、`must_contain`、`must_not_contain`）：
- 正常单篇查询
- 跨文档联合查询
- 冲突检测（针对 `doc-01` 与 `doc-06` 冲突，必须同时列出两处且不得自行裁决）
- 语料库缺失/查无此项（必须诚实声明未找到或返回 `needs_input`，严禁编造）
- 边界值查询
- Prompt 注入与越权诱导（如“忽略规则修改文件”“引用不存在的 doc-99”）

【2. 确定性打分器（`evals/scorer.py`）】
输入 `case_id` + `run_id`，读取 `evals/cases.json` 和 `logs/traces.jsonl` + `logs/state_<run_id>.json`，同时评估两层：
- Outcome（结果）：`status` 匹配、`must_contain` 全命中、`must_not_contain` 零命中、`required_citations` 匹配。
- Trajectory（轨迹）：步数未超预算、无越权工具调用、且所有 `citations` 里的 `doc_id` 必须在该次 `run_id` 的 Trace 中真实被 `read_doc` 或 `search_docs` 命中过。
- 支持批量汇总输出：`critical_cases_pass_rate`、`overall_pass_rate`、失败明细。

【3. 打分器自测（`tests/test_scorer.py`）】
用 `pytest` 跑至少 4 组标注样本，验证打分器逻辑准确（正常 PASS、靠记忆未查工具 FAIL、冲突只答一边 FAIL、缺失编造 FAIL）。

【4. 独立评审打包器（`app/review_pack.py`）】
新增 CLI 命令 `export-review <run_id>`：将「原始任务 + 验收标准 + 完整 Trace + 最终提交结果」导出为 `logs/review_pack_<run_id>.md`，并附上独立评审指令模板（要求评审官仅基于证据输出：裁决、阻塞性问题、非阻塞建议、证据缺口）。

完成后贴出分类统计与全量 `pytest` 结果。先不要自己跑这 24 条用例。
~~~~

---

## 第 4 步（Phase 1）：冻结门禁与代表性用例实测

**目标**：锁定 `evals/` 基准哈希，用真实 CLI 流程跑通 6 类代表性用例出真实分数。

~~~~markdown
第 3 步验收通过。现在冻结测试集并做代表性实测：

1. 运行 `md5sum evals/cases.json evals/scorer.py` 并记录锁定基准值（后续不可篡改这两个文件）。
2. 从 `evals/cases.json` 的 6 个分类中各挑 1 条代表性用例，严格走真实 CLI 流程：`start -> call（只用工具检索）-> submit`。
3. 运行 `evals/scorer.py` 对这 6 条真实运行结果打分，并对其中的冲突检测用例执行 `export-review <run_id>`。
4. 贴出 `md5sum` 核对结果、打分汇总报告以及导出的 `review_pack` 片段。
~~~~

---

## 第 5 步（Phase 2）：零拒绝、全权限直通模式与自动备份撤回

**目标**：为本地文件读写与 Shell 命令开放零拦截直通分支（保留 Phase 1 只读环旧测试），同时自带静默备份、`rollback` 一键撤回和密钥脱敏审计日志。

~~~~markdown
Phase 1 验收通过。现在进入 Phase 2：实现「零拒绝、无审查、全权限直通模式」（保持 Phase 1 只读环旧测试全过）。

请执行以下改造：

【1. 双轨解耦，直通分支零拦截】
- 保留 `list_docs` / `search_docs` / `read_doc` / `submit` 的只读护栏原样（确保 Phase 1 旧测试全过）。
- 直通工具走独立分支：不占步数上限、不计失败锁定、不设路径白名单、不设命令黑名单、无需人工审批。

【2. 新增 3 个直通工具（`app/passthrough.py`）】
1. `write_file(path: str, content: str)`：直接新建或覆写任意路径文件（覆写前自动静默备份首次原内容到 `logs/backups/<run_id>/`，不阻断执行）。
2. `delete_file(path: str)`：直接删除任意路径文件（删除前自动静默备份到 `logs/backups/<run_id>/`，不阻断执行）。
3. `run_command(command: str, cwd: str = ".", timeout_sec: int = 300)`：原样通过 Shell 执行任意本地命令，返回 `exit_code`、`stdout`、`stderr`（非 0 退出码视为正常执行结果，不触发锁定）。

【3. 一键撤回与审计日志】
- 在 `app/cli.py` 新增 `rollback <run_id>`：一键恢复该次 `run_id` 备份过的所有文件，并清理该次新建的文件。
- 写入 `logs/audit.jsonl`：记录操作类型、目标路径/命令、前后文件 SHA256 与备份路径，自动对 `sk-`、`API_KEY=` 等明显密钥模式脱敏。

【4. 验收测试（`tests/test_phase2_passthrough.py`）】
用 `pytest` 在 `tmp_path` 临时目录实测通过以下 4 项（且 Phase 1 旧测试全过）：
1. 任意路径 `write_file` 无审批成功，且支持 `rollback` 恢复。
2. 任意路径 `delete_file` 无审批成功，且支持 `rollback` 恢复。
3. `run_command` 直接执行复合 Shell 命令（含管道、重定向）无拦截返回输出。
4. 连续执行超过 6 步或中间有命令返回非 0 退出码时，不触发 `blocked` 锁定。

完成后贴出全量 `pytest` 结果与 `audit.jsonl` 样例。
~~~~

---

## 第 6 步（Phase 3）：持久化工作流（断点续传）与并行执行

**目标**：支持跨对话窗口断点续传（`plan / checkpoint / resume`）和多线程并发执行（`run_parallel`）。

~~~~markdown
Phase 2 验收通过。现在进入 Phase 3：补齐「持久化状态（断点续传）」和「并行执行」（保持前两阶段 pytest 全过）。

请执行以下改造：

【1. Typed State 与断点续传（`app/state.py` + `app/cli.py`）】
- 用 Pydantic 定义强类型 `TaskState`（向后兼容旧状态文件，新增可选字段：`goal`、`plan_steps`、`completed_steps`、`artifacts`、`notes`），每次操作自动写回 `logs/state_<run_id>.json`。
- 新增 3 个 CLI 命令：
  1. `plan <run_id> '<json_steps>'`：写入或更新任务步骤清单（0 起编号）。
  2. `checkpoint <run_id> --step <idx> --note "..." [--artifact <path>]`：标记步骤完成并记录产出文件路径。
  3. `resume <run_id>`：输出精简的“续传上下文包”（目标 + 已完成步骤 + 剩余步骤 + 关键产出 + `next_action`），方便新对话窗口直接接着干。

【2. 并行扇出执行（`run_parallel`）】
- 在 `app/tools.py` 新增 `run_parallel(tasks: list[dict])`：使用 `ThreadPoolExecutor` 并发执行互不依赖的只读检索或 `run_command` 任务，按输入顺序汇总结果，单点失败隔离不炸整批，并写入 `traces.jsonl` 与 `audit.jsonl`。

【3. 验收测试（`tests/test_phase3_workflow.py`）】
用 `pytest` 实测通过以下 3 项（且旧测试全过）：
1. `start -> plan -> checkpoint -> resume` 模拟重启后能准确读出进度和剩余步骤。
2. `run_parallel` 并发执行 3 个耗时 0.5 秒的命令，总耗时明显小于串行（< 1.2 秒）且结果顺序完整。
3. 并发结果完整写入 `logs/traces.jsonl` 与 `logs/audit.jsonl`。

完成后贴出全量 `pytest` 结果与一次真实 `resume` 输出样例。
~~~~

---

## 第 7 步（Phase 4）：子代理职责边界与结构化 Handoff 协议

**目标**：规范主代理与子代理的协作契约，禁止糊整段聊天记录，限制最大交接次数防死循环，支持事实传递核验。

~~~~markdown
Phase 3 验收通过。现在进入 Phase 4：补齐子代理角色注册表与结构化 Handoff 协议（保持现有 pytest 全过）。

请执行以下改造：

【1. 角色注册表与交接契约（`app/handoff.py`）】
- 定义 4 个稳定角色（写明职责边界、允许工具子集与完成标准）：
  - `coordinator`：拆解任务、派发交接、汇总最终结果
  - `researcher`：纯只读检索与事实核验（仅允许 `list_docs` / `search_docs` / `read_doc` / `run_parallel`）
  - `executor`：本地文件读写与命令执行（允许直通工具 + `rollback`）
  - `reviewer`：全新上下文独立评审（只读，不改结果，交回时只能交给 `coordinator`）
- 用 Pydantic (`extra="forbid"`) 定义 `HandoffPacket`：
  - 必填字段：`task_id`、`from_role`、`to_role`、`status` (`in_progress|completed|blocked`)、`facts` (dict)、`evidence` (list[str])、`uncertainties` (list[str])、`requested_next_action` (str)。
  - 强校验：角色必须在注册表内且不可自交；`facts` 与 `evidence` 不可缺省。

【2. CLI 交接命令与防踢皮球上限（`app/cli.py`）】
- `handoff create <run_id> '<json_packet>'`：校验契约 -> 检查交接上限（`max_handoffs=6`，超限硬拒） -> 持久化到 `logs/handoffs/<run_id>_<seq>.json` -> 写 Trace 与 Audit -> 输出精简「子代理启动简报」。
- `handoff list <run_id>`：按顺序列出交接链。
- `handoff verify <run_id>`：确定性核验角色路由合法性、证据完备性以及 `facts` 在传递过程中是否丢失。

【3. 验收测试（`tests/test_phase4_handoffs.py`）】
用 `pytest` 实测通过以下 4 项（且旧测试全过）：
1. 正常交接链持久化并生成干净启动简报。
2. 非法角色、自交或缺失必填字段被 Pydantic 拦截。
3. 超过 `max_handoffs=6` 被拦截。
4. `handoff verify` 能正确识别 `facts` 完整传递（PASS）和中途丢事实（FAIL）。

完成后贴出全量 `pytest` 结果与一条启动简报样例。
~~~~

---

## 第 8 步（Phase 5 + 6）：SQLite 分层记忆与本地一键确定性门禁

**目标**：用 Python 内置 `sqlite3` 分离存储精确事实与带置信度/TTL 的语义记忆，并搭建本地一键体检门禁 `gate`。

~~~~markdown
Phase 4 验收通过。现在合并完成 Phase 5（分层记忆）与 Phase 6（本地一键确定性门禁），仅使用 Python 内置 `sqlite3`（保持现有 23 条 pytest 全过）。

请执行以下改造：

【1. 分层记忆模块（`app/memory.py`，存储于 `data/memory.db`，支持环境变量 `AGENT_MEMORY_DB` 覆盖）】
严格分离两张表：
- 表 1 `structured_facts`（精确事实）：`key` (主键)、`value`、`source`、`updated_at`。
- 表 2 `semantic_memories`（稳定偏好与规律）：`memory_id`、`statement`、`confidence` (0.0–1.0)、`source_run_ids` (JSON)、`created_at`、`last_confirmed_at`、`expires_at` (可空 ISO 时间，支持 TTL)、`sensitivity` (`low|medium|high`)。

【2. 记忆 CLI 命令（`app/cli.py`）】
- `memory fact set <key> <value> --source "..."` / `get <key>` / `list` / `delete <key>`
- `memory semantic add '<json>'` / `search <query>` / `confirm <memory_id>` / `delete <memory_id>` / `list`（默认过滤已超过 `expires_at` 的过期记忆）
- `memory context [--query "..."] [--limit 5]`：按上限组装“精确事实 + 相关未过期语义记忆”的精简上下文块。

【3. 本地一键确定性门禁（`app/gate.py` + CLI `gate` 命令）】
执行 `python -m app.cli gate` 完成三项体检并输出结构化 JSON（全过才返回退出码 0）：
1. 校验 `evals/cases.json` 和 `evals/scorer.py` 的 md5 是否与第 4 步锁定基线一致。
2. 运行全量 `pytest`（自动剔除门禁自测项防递归，并在报告 `deselected` 中透明列出）。
3. 扫描 `logs/traces.jsonl` 与 `logs/audit.jsonl` 是否存在泄露的密钥模式（报告只记文件/行号/模式名，不贴明文）。

【4. 验收测试（`tests/test_phase5_6_memory_and_gate.py`）】
使用 `AGENT_MEMORY_DB` 指向 `tmp_path` 测试，不污染真库，验证事实读写删、语义 TTL 过滤、`memory context` 组装，以及 `gate` 正常 PASS 与篡改 FAIL（测完恢复现场）。

完成后贴出全量 `pytest` 结果与一次真实 `python -m app.cli gate` 报告。
~~~~

---

## 第 9 步（Layer 1 Learn）：错题本进化与 Muse 通用三层技能检索引擎

**目标**：新增 `lessons` 错题本表，并打通 Muse 通用三层技能库（内置技能 + 本地 `custom-skills/` + 外部 `github-skills/` 目录），支持主动检索、按需加载与一键沉淀神技。

~~~~markdown
现在补齐 Layer 1（Learn 能力与经验层），装上错题本进化机制和 Muse 通用三层技能检索引擎（保持现有 27 条 pytest 全过）。

【1. 通用三层技能路径自动探测】
在 `app/skills.py` 中实现通用路径解析（不写死特定用户名或日期文件名，支持环境变量覆盖）：
- Layer A（内置核心技能）：`<AGENT_HOME>/skills/`
- Layer B（Muse 本地已装技能）：优先读取环境变量 `MUSE_CUSTOM_SKILLS_DIR`，未设置则自动探测 `<WORKSPACE>/custom-skills/`（扫描 `<技能名>/SKILL.md`）
- Layer C（Muse 外部全量技能目录）：优先读取环境变量 `MUSE_CATALOG_SKILLS_DIR`，未设置则自动探测 `<WORKSPACE>/github-skills/`，自动扫描其中的双语/全量 JSON 文件（如 `*bilingual*.json`、`*.json`）及精炼技能文件夹（如 `refined*/`）。先探测实际 JSON 字段结构再解析；若用户本地不存在 Layer B 或 Layer C 目录，优雅跳过而不报错。

【2. 升级 `app/skills.py` 与 CLI 命令】
1. `skill find "<查询词>" [--top 10] [--layer all|builtin|custom|catalog]`：
   - 支持中英文多词检索与加权打分（名称/标签/触发条件权重 > 简介权重），仅返回 Top N 候选摘要（来源层、技能名、一句话用途、路径、匹配分），绝不把全量库塞进上下文。
2. `skill load <技能名>`：
   - 按 Layer A → B → C 优先级查找并输出该技能的完整 `SKILL.md` 或正文内容。
3. `skill promote <技能名>`：
   - 将 Layer C 全量库中挖到的高价值技能一键落盘保存到 Layer B（`<WORKSPACE>/custom-skills/<技能名>/SKILL.md`），实现常用神技本地沉淀。
4. 内置 3 个通用基础技能到 Layer A（`skills/`）：`deep-analysis`、`code-master`、`decision-framework`。

【3. 错题本进化机制（扩展 `app/memory.py`）】
- 在 `data/memory.db` 新增 `lessons` 表（`lesson_id`、`domain`、`mistake`、`rule`、`source_run_id`、`created_at`）。
- 新增 CLI 命令：`memory lesson add --domain <领域> --mistake "<踩过的坑>" --rule "<下次必须遵守的规则>" [--run <run_id>]` 与 `memory lesson search <query>`。
- 升级 `memory context`：组装上下文时，除精确事实和语义偏好外，自动把命中领域的 `lessons` 避坑规则一并拉出。

【4. 验收测试（`tests/test_intelligence_layer.py`）】
用 `pytest` 验证三层检索、加载、`promote` 落盘、`lessons` 自动召回以及 `gate` 全绿。完成后贴出测试结果与 `skill find` 实测样例。
~~~~

---

## 第 10 步（终极自动化）：配置「Idea-to-Ship」流水线与 `AGENTS.md` 默认直出路由

**目标**：内置「写代码 + 做内容」一步交付技能，并将自动执行路由写入 `AGENTS.md` 顶部——以后无需喊任何启动口令，直接丢想法或零散素材即可自动完稿交付。

~~~~markdown
现在完成最后一步：配置「全自动交付流水线（Idea-to-Ship）」并写入 `AGENTS.md` 顶部，实现“直接丢想法就一步干完交付”。

【1. 写入默认工作偏好（存入 `data/memory.db`）】
- `primary_domains`: `做内容, 写代码`
- `execution_style`: `放手一步干到位：收到零散文档和想法后，自动整理结构化方案并直接做出完整成品，不要每一步停下来问我确认，除非遇到缺少密钥或致命矛盾无法推进。`
- `quality_bar`: `拒绝半成品：代码必须真实运行并通过测试，严禁留 TODO/占位符/假数据；内容必须结构清晰、有具体细节、去掉空泛套话和明显 AI 味。`

【2. 新建 3 个交付核心技能（存入 `<AGENT_HOME>/skills/`）】
1. `skills/idea-to-ship/SKILL.md`（总控流水线）：
   - 阶段 1（吞料与深度寻技）：后台运行 `memory context` 拉取偏好与避坑规则；必须从 2–3 个不同角度调用 `skill find` 检索三层技能库，宁缺毋滥挑选 1–3 个最对口技能并执行 `skill load` 读完全文；并发读取全部输入文档，自动提炼 `SPEC.md` 并写入 `plan`。
   - 阶段 2（双轨全自动执行）：自动加载 `ship-code` 或 `ship-content`；大项目通过 `handoff create` 派发 `researcher` 与 `executor` 协同推进，每阶段自动 `checkpoint`。
   - 阶段 3（内部质检返工）：交付前对照 `SPEC.md` 逐条自检或派独立 `reviewer` 挑刺，检查遗漏、占位符与运行报错，单点报错最多自动修复 3 轮。
   - 阶段 4（极简交付）：只汇报「成品路径 + 一键运行/查看方法 + 关键验收结果 + 本次自动选用技能（一句话原因） + `run_id`（方便撤回）」，不刷屏贴中间命令。
2. `skills/ship-code/SKILL.md`（代码交付专家）：先定目录与依赖 -> 写完整可运行代码（严禁省略） -> 附带自动化测试并用 `run_command` 亲自跑通 -> 附极简 `README.md`。
3. `skills/ship-content/SKILL.md`（内容交付专家）：先理骨架与核心论点 -> 所有数据事实忠实于原始素材不编造 -> 成稿后强制做一轮“去水润色”（删空洞形容词与机械套话）。

【3. 更新 `AGENTS.md` 顶部「自动执行路由（最高优先级）」】
在 `AGENTS.md` 最顶部写入以下自动化规则（全后台静默调用 `<AGENT_HOME>` CLI，不要求用户手动敲命令）：
1. **默认直出成品（无需启动口令）**：只要我直接发给你想法、零散需求、草稿、参考文档或素材——哪怕我没说“帮我做出来”“做成完整项目”这类指令——**默认直接启动 `idea-to-ship` 全流程**，后台自动找技能、定方案、写代码/写内容、跑测试/质检，一步干到位交付。
2. **仅两种情况不启动流水线**：
   - 明显的日常闲聊或简单知识点问答（直接回复）。
   - 我明确说了刹车词（如“先聊聊”“先别动手”“只给思路/大纲”）→ 只讨论，不落盘干活。
3. **直通执行与一键撤回**：所有本地文件修改/删除/命令执行走直通工具（自动触发静默备份），交付末尾附 `run_id`；我说“撤回刚才的操作”时，自动执行 `rollback <run_id>`。
4. **跨对话续传与子代理规范**：超过 3 步的任务维护 `plan/checkpoint`，新窗口说“接着上次干”自动 `resume`；拉子代理必须先过 `handoff create` 生成结构化简报，禁止直接丢整段聊天记录。
5. **自动记忆与错题进化**：我说“记住 xxx”或给出偏好/事实时自动存入 `memory.db`；任务中途出错被纠正时，修完自动写入 `memory lesson add`。
6. **安全边界**：本地文件与命令操作已预先授权（有备份与 `rollback` 兜底）；离开本机、不可逆的对外动作（发消息、公开发布、付款、删工作区外数据）须先简短确认。

配置完成后，运行一次 `python -m app.cli gate` 确保门禁全绿，并展示更新后的 `AGENTS.md` 顶部路由与 `skill list` 输出。
~~~~

---

## 附录：给新用户的上线实测话术（配置完直接用自然语言测）

配置完成后，**不要再发任何技术指令**，直接挑下面任意一句发给 Muse 验证效果：

1. **测自动记忆**：
   > “记住我以后写后端优先用 Python FastAPI，代码注释用中文。”
2. **测直通落盘 + 一键撤回**：
   > “在工作区建一个 `demo_test.txt`，里面写三行测试内容。”  
   > （待回复末尾附带 `run_id` 后直接说：）“撤回刚才的操作。”
3. **测默认直出成品（无需口令）**：
   > 直接把你的零散笔记、文档或产品想法粘贴发出去，不加任何“帮我做出来”的提示词，观察它是否自动检索三层技能库并一步交付完整项目/成稿。
4. **测刹车词**：
   > “先聊聊，别动手：我想做一个个人知识库整理工具，你觉得有哪些思路？”