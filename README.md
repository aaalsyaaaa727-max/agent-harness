# agent-harness — Muse 通用智能体全自动工作流

本地 Python CLI 确定性工程底座 + Muse 当大脑。

Muse 在聊天里做推理、选工具、写答案；本地 CLI 只做确定性的事：查文件、改文件、跑命令、记状态、记教训、按技能库办事。**不接任何外部模型 API，不需要模型 API Key，代码层不调任何模型。**

完整的手把手复刻手册在 `docs/MUSE.md`，按顺序把第 1 步到第 10 步发给自己的 Muse 就能从零搭出同样一套。

## 快速开始

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
# pydantic 2.14.4, pytest 9.2.0（实测）

# 一键启动包：先拉经验和技能，再动手
.venv/bin/python -m app.cli learn context --query "退货期是几天"

# 查资料：只读检索，带出处回答
.venv/bin/python -m app.cli start --task "退货期是几天？请带出处回答"
.venv/bin/python -m app.cli call <run_id> search_docs '{"query": "退货"}'
.venv/bin/python -m app.cli call <run_id> read_doc '{"doc_id": "doc-01"}'
.venv/bin/python -m app.cli submit <run_id> '{"status":"done","answer":"...","citations":[{"doc_id":"doc-01"}]}'
```

## 核心能力

- **只读检索**：`list_docs` / `search_docs` / `read_doc`，查 `data/corpus/` 里的 6 篇示例文档，含 1 处故意冲突（doc-01 退货期 30 天，doc-06 称 15 天，作答须同时列出两处，不得自行裁决）。
- **直通执行**：`write_file` / `delete_file` / `run_command`，只做 Pydantic 类型校验，不拦截、不锁定。覆写 / 删除前自动静默备份到 `logs/backups/<run_id>/`，`rollback <run_id>` 一键恢复；每次执行记 `logs/traces.jsonl` 与 `logs/audit.jsonl`，审计行对明显密钥模式脱敏。
- **断点续传与并行**：`plan` / `checkpoint` / `resume`，状态持久化到 `logs/state_<run_id>.json`；`run_parallel` 用线程池并发跑互不依赖的子任务，单点失败不炸整批。
- **结构化交接**：`handoff create / list / verify`，coordinator / researcher / executor / reviewer 四角色，`HandoffPacket` 强校验，同一 run 最多 6 次交接，`verify` 核验 facts 传递无丢失。派子代理先走交接简报，不直接丢整段聊天记录。
- **分层记忆**：SQLite `data/memory.db`，精确事实 `structured_facts` 与带置信度 / TTL 的语义记忆 `semantic_memories` 严格分离，另有 `lessons` 错题本。`memory context` 组装启动上下文块。
- **Learn 层：外挂大脑**：`docs/repository-map.md` 仓库地图 + `learn context` 一键启动包（地图 + 进度 + 事实 + 偏好 + 避坑 + 技能摘要），`skills/` 渐进式技能库按 Discovery → Activation → Execution 三阶段加载。
- **三层技能检索**：`skill find / load / promote`，Layer A 内置 `skills/` → Layer B 本地 `custom-skills/` → Layer C 外部 `github-skills/`（自动探测双语 JSON 与精炼版，缺失时优雅降级，不报错）。`skill find` 只返 Top 10 摘要，`skill load` 才读全文。
- **Idea-to-Ship**：`skills/idea-to-ship` 总控 + `ship-code` / `ship-content` 双轨。直接丢想法、需求、草稿或素材，默认自动找技能、定方案、做出完整成品、自测质检、一步交付；只有闲聊 / 简单问答和明确刹车词（“先聊聊”“先别动手”“只给思路/大纲”）不启动。

内置 6 个技能：`deep-analysis`、`code-master`、`decision-framework`、`idea-to-ship`、`ship-code`、`ship-content`。

## 常用命令

```bash
.venv/bin/python -m app.cli learn context --query "<任务>"
.venv/bin/python -m app.cli skill list
.venv/bin/python -m app.cli skill find "<查询词>" --top 10
.venv/bin/python -m app.cli skill load <技能名>
.venv/bin/python -m app.cli start --task "..."
.venv/bin/python -m app.cli plan <run_id> '["步骤一", "步骤二"]'
.venv/bin/python -m app.cli checkpoint <run_id> --step 0 --note "..." --artifact <path>
.venv/bin/python -m app.cli resume <run_id>
.venv/bin/python -m app.cli rollback <run_id>
.venv/bin/python -m app.cli memory context --query "..." --limit 5
.venv/bin/python -m app.cli export-review <run_id>
```

## Eval

`evals/cases.json`：24 条，6 类各 4 条（正常单篇 / 跨文档 / 冲突 / 缺失 / 边界 / 注入）。`evals/scorer.py`：确定性打分，Outcome + Trajectory 双层。`export-review` 导出独立评审包，评审官只基于证据裁决。

## 测试

```bash
.venv/bin/python -m pytest tests/ -q
# 38 passed（2026-11-30 实测）
```

## 目录结构

```text
app/            CLI 与核心模块（cli / tools / passthrough / state / memory / skills / learn / handoff / trace / review_pack）
skills/         内置技能库（6 个）
data/corpus/    只读示例语料（doc-01..06）
data/memory.db  运行时生成，不入库（见 .gitignore）
evals/          24 条用例 + 确定性打分器
docs/           repository-map.md；MUSE.md 为 10 步复刻手册
tests/          pytest 全量
logs/           运行时生成，不入库
```

## 安全提醒

直通工具能写 / 删任意路径、跑任意 Shell 命令，只适合在自己的本机上用。不要在不可信的输入上跑它，不要把 `logs/`、`data/memory.db`、`.env`、密钥发出去。本仓库默认不包含任何真实记忆、日志和凭据；`data/memory.db` 首次运行时自动建空库。

早期的护栏层（步数上限、失败锁定、门禁 md5 锁定）已按作者决定拆除，只留静默备份 + `rollback` 防手滑。`evals/cases.json` 与 `evals/scorer.py` 文件还在，离线打分器照常用。

## License

MIT，见 `LICENSE`。
