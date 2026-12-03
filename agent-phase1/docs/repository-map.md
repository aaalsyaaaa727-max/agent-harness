# Repository map — agent-phase1 (v8 通用智能体内核完全体版)

工作区：~/workspace/agent-phase1/（全本地 Python，.venv，零额外依赖）

目录：
- app/cli.py — 唯一入口：orch/repomap/refine/reflect/autopilot/github/learn/skill/memory/start/call/submit/plan/checkpoint/resume/rollback/handoff/logs
- app/orchestrator.py — 动态任务图与多专家协同内核 v8（LangGraph 有环图+Send扇出+defer汇聚栅栏+超步回溯 + Magentic-One 双账本防空转 + 上游产出自动注入 + 有界重试 + Git Worktree 并发隔离与自动合并清理）
- app/perception.py — 环境感知引擎 v8（`autopilot see`：本地 `127.0.0.1` 静态服务 + Playwright/Chromium 无头截屏 + Console/PageError/390px 横向溢出检测）
- app/memory.py — 分层记忆与错题本 v8（SQLite WAL + FTS5 BM25 中英混合倒排检索 + `consolidate` 过期清理与高相似自动合并 + `skill_usage` 闭环）
- app/repomap.py — 空间代码感知（动态 Python AST + TS/JS 符号级代码地图）
- app/refine.py — 择优精修反射弧（多轮精修择优防退化）
- app/reflect.py — 事后反思与技能自合成（复盘轨迹 + 自动沉淀新 SKILL.md 到 custom-skills）
- app/github_skills.py — GitHub 深度侦察（`github scout` / `github inspect` / `skill discover|install|auto`）
- app/autopilot.py / app/quality_audit.py — 5 阶段前沿全自动启动、严格蓝图校验、客观审计与构建测试 verify
- app/skills.py + skills/ — 7 核心内置技能 + `skill recall` 宽召回 25 条语义精排 + 磁盘缓存 + 反馈闭环
- data/corpus/doc-01..06.md — 语料；evals/ — 24 条问答用例 + 12 条技能检索基准 + 打分器
- app/learn.py / app/state.py（原子写）/ app/trace.py（并发锁）/ app/tools.py / app/passthrough.py / app/handoff.py / app/logs_mgmt.py

常用命令（.venv/bin/python -m app.cli）：
- orch init|status|dispatch [--worktree]|step|retry|add-node|join [--merge --cleanup --verify-cmd]|rewind <run_id>
- autopilot start|blueprint|see <target>|audit|verify
- memory fact|semantic|lesson|consolidate [--apply]
- repomap build <项目目录> / refine record|best <run_id> / reflect run|synthesize-skill
- github scout "<英文>" --limit 5 / github inspect <owner/repo>
- skill recall|pick|discover|install|load|promote|feedback|reindex
测试：.venv/bin/python -m pytest tests/ -q && .venv/bin/python -m evals.skill_eval
