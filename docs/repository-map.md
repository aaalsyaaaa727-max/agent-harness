# Repository map — agent-harness

工作区：~/workspace/agent-harness/（全本地 Python，.venv，Python 3.12）

目录：
- app/cli.py — 唯一入口：learn/skill/memory/start/call/submit/plan/checkpoint/resume/rollback/handoff
- app/learn.py — learn context 一键上下文组装（地图+进度+事实+偏好+避坑+技能摘要）
- app/skills.py + skills/ — 渐进式技能库（list/load/run-ref）
- app/memory.py — 分层记忆 SQLite data/memory.db（facts/semantic/lessons）
- app/state.py — 任务状态，存 logs/state_<run_id>.json
- app/tools.py — 只读检索 list_docs/search_docs/read_doc + run_parallel
- app/passthrough.py — 直通 write_file/delete_file/run_command，覆写/删除前静默备份
- app/handoff.py — 子代理结构化交接（coordinator/researcher/executor/reviewer）
- app/trace.py — logs/traces.jsonl；app/review_pack.py — 独立评审包
- data/corpus/doc-01..06.md — 检索语料；evals/ — 24 条用例 + 确定性打分器
- logs/ — traces/audit/state_*/handoffs/backups；tests/ — pytest 全量

常用命令（.venv/bin/python -m app.cli）：
- learn context --query "<任务>" — 启动包：地图+进度+事实+偏好+避坑+技能摘要
- skill list / skill load <名> / skill run-ref <名> <文件>
- start --task "..." / call <run_id> <工具> '<json>' / submit <run_id> '<json>'
- plan / checkpoint / resume / rollback <run_id>
- memory fact|semantic|lesson ... / memory context
测试：.venv/bin/python -m pytest tests/ -q
