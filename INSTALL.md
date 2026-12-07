# 安装说明

## 环境
- Python 3.11+
- 可选：GitHub Token（只放环境变量 `GITHUB_TOKEN`，不要写进文件）

## 安装
```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python -m pytest tests -q
```

## 第一次运行
```bash
.venv/bin/python -m app.cli autopilot start --task "你的复杂任务" --project-dir "$PWD"
.venv/bin/python -m app.cli contract gate <run_id>
.venv/bin/python -m app.cli usage stats
```

## 放进 Muse
1. 把整个目录放到你的 workspace，例如 `~/workspace/agent-phase1/`。
2. 把 `AGENTS.template.md` 的内容合并进你自己的 `~/AGENTS.md`，按你的习惯改。
3. 你的私人记忆、账号、连接器不在包里，需用你自己的账号重新授权。
4. `custom-skills/` 是空目录，放你自己挑选并确认许可证的技能；不要整包复制别人的技能库。

## 边界
- 复杂任务走执行合同，候选/清单/简报不算完成。
- GitHub 检索只找和对比，不自动安装外部技能。
- 宿主层外不能物理阻止第一次直接写文件，也不能证明内部推理。

## 可选依赖
- 向量神经后端：`fastembed` / `sentence-transformers` / `numpy`（不装则用内置向量）
- 视觉感知完整模式：Playwright + Chromium（不装则感知降级）

## 审计看守（可选）
`hooks/audit-watchdog.sh` 是 Muse hook 脚本示例：每 5 分钟核查文件修改是否有合同预编辑阶段覆盖。按你的 Muse hook 配置接入，路径按你的 workspace 调整。

## Windows
把 `.venv/bin/` 换成 `.venv\Scripts\`。
