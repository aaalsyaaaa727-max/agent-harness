# Repository map — agent-phase1 (v10.5 本地+GitHub 并行找技能 + 向量加速 + 只读记忆桥版)

工作区：~/workspace/agent-phase1/（全本地 Python，.venv，零新增依赖）

目录：
- app/cli.py — 唯一入口：domain/pipeline/verifier/orch/repomap/patch/shadow/ctx/refine/reflect/autopilot/github/learn/skill/memory/direction/start/call/submit/plan/checkpoint/resume/rollback/handoff/logs
- app/repomap.py — PageRank 引用图谱代码地图 v9（偷师 Aider：提取定义+跨文件引用边、纯 Python Personalized PageRank、`--focus` 焦点加权、`--max-chars` 预算裁切）
- app/patch_tool.py — 结构化局部补丁与影子 Git 快照 v9（偷师 Codex CLI `apply_patch` 上下文锚点防误改 + Gemini CLI Shadow Git 零污染快照/diff/恢复）
- app/context_guard.py — 大输出 SQLite FTS5 外置防爆窗 v9（偷师 Continuous-Claude-v3：超 4KB 日志自动分块入 FTS5，返回摘要+报错行+检索句柄）
- app/domain_router.py / app/pipeline.py / app/verifier.py — v10.2 精准领域识别（否定过滤+目录特征）/ 领域流水线 / 硬验收+自动回退
- app/vector_index.py — v10.5 本地多语言向量索引（增量 SQLite `logs/skill_vectors.db`，fastembed 已装并索引、numpy 矩阵加速 M@q）+ Hybrid RRF 融合进 skill recall/auto-find（默认本地+GitHub 并行，`--local-only` 只查本地）
- app/memory_bridge.py — v10.5 只读宿主记忆桥（摘录 ~/MEMORY.md 等进 memory context，绝不回写）
- app/memory.py — 分层记忆与时序溯源 v10.2（`(key,scope)` 复合主键 + `check-md` 体检 + SQLite WAL + FTS5 BM25 + `fact_history`/`semantic_supersede` 时序失效链 + `consolidate`）
- app/perception.py — 环境感知引擎 v9（`autopilot see`：本地 `127.0.0.1` 服务 + Playwright/缓存 Chromium 无头截屏，CLI 模式下未测指标诚实返回 `null`）
- app/autopilot.py / app/quality_audit.py — 5 阶段前沿全自动启动、严格蓝图校验、客观审计、构建验证 verify + 偷师 `codex-plugin-cc` 的 `autopilot review` 四维对抗评审单
- skills/ — 7 核心内置技能（skill recall 宽召回 25 条语义精排）；data/corpus/doc-01..06.md 语料；evals/ 24 条问答 + 12 条技能基准
- app/orchestrator.py — 动态任务图与多专家协同内核 v8（有环图/双账本/上游产出注入/有界重试/超步回溯/Worktree 隔离与 `join` 自动合并清理）
- app/refine.py / app/reflect.py / app/github_skills.py / app/skills.py / app/learn.py / app/state.py / app/trace.py / app/tools.py / app/passthrough.py / app/handoff.py / app/logs_mgmt.py

常用命令（.venv/bin/python -m app.cli）：
- repomap build <目录> [--focus f1,f2] [--max-chars 8000]
- patch apply --patch-file <文件> | --json '<...>' [--dry-run]
- shadow snapshot|log|diff|restore <目录>
- ctx capture|search|get|list
- memory fact set|get|history|list|delete / semantic add|search|supersede|list / consolidate [--apply]
- autopilot start|blueprint|see|audit|verify|review <目标>
- orch init|status|dispatch [--worktree]|step|retry|add-node|join [--merge --cleanup --verify-cmd]|rewind <run_id> / pattern|waves
- domain classify "<任务>" [--project-dir] / skill auto-find "<任务>" [--domain] [--allow-external] / skill vector-index [--backend] [--force] / pipeline init|status|advance / verifier gate|checkpoint <目录> [--run] / github benchmark / memory check-md
测试：.venv/bin/python -m pytest tests/ -q && .venv/bin/python -m evals.skill_eval
