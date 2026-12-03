# Agent Harness v9

一个零外部运行时依赖（纯 Python 标准库）的本地通用智能体编排与记忆底层框架，将 **动态任务图多专家协同、PageRank 代码地图、原子 Diff 补丁与影子快照回滚、上下文防爆仓看门狗、SQLite FTS5 + 时序溯源记忆库、三层技能渐进式加载与全自动质检闭环** 整合为开箱即用的 CLI 工具链。

## 核心能力一览

| 模块 | 能力说明 | 核心入口 |
|---|---|---|
| **Idea-to-Ship 自动驾驶** | 从自然语言需求自动生成蓝图、GitHub 参考侦察、代码校验与对抗式红队评审 | `autopilot start / blueprint / verify / review / audit` |
| **动态任务图 + 多专家协同** | DAG 依赖调度、Git Worktree 隔离并行、路径冲突校验、有界重试与汇聚合并 | `orch init / dispatch / status / join` |
| **PageRank 代码地图** | 零依赖 AST/正则符号解析 + 引用图 PageRank 排序，按字符预算输出核心地图 | `repomap build <dir> --focus <files> --max-chars 8000` |
| **原子补丁 & 影子快照** | Codex 风格原子 Diff 应用（支持 `--dry-run` 与备份）+ 影子 Git 无损回滚 | `patch apply` / `shadow snapshot / diff / restore` |
| **上下文防爆仓看门狗** | 长日志/大文件自动落盘并按需检索片段，防止上下文窗口溢出 | `ctx capture / search / get / list` |
| **环境视觉感知** | 本地起服 + 无头 Chromium 多视口截屏（1280×800 / 390×844），诚实标注测量能力 | `autopilot see <dir>` |
| **时序记忆 & FTS5 检索** | SQLite FTS5 BM25 语义检索 + 事实变更自动归档历史 + 冗余整合 | `memory fact / semantic / lesson / consolidate` |
| **三层技能渐进加载** | Layer A 内置核心（7）+ Layer B 本地扩展（4 预置）+ Layer C 目录索引 | `skill list / recall / load / promote` |

## 一键安装

前置要求：Python 3.10+（Linux / macOS / WSL）。

```bash
git clone <your-repo-url> agent-harness-v9
cd agent-harness-v9
bash install.sh
```

脚本会自动完成环境部署、初始化纯净 `data/memory.db`、配置隔离 `.venv`（离线时自动回退系统 `python3`）、创建 `~/bin/agent-cli` 快捷命令，并自动跑完 **80 项 `pytest` 全量测试 + 12/12 技能评测 + v9 命令验收**。

### 常用参数

```bash
bash install.sh --target-home /tmp/test-home   # 隔离目录试装（不修改当前 $HOME）
bash install.sh --no-venv                      # 直接使用系统 python3
bash ~/workspace/agent-phase1/doctor.sh        # 随时运行全量体检
bash uninstall.sh                              # 卸载核心代码（保留个人记忆文件）
```

## 目录结构

```text
agent-harness-v9/
├── install.sh              # 一键安装与自动验收入口
├── doctor.sh               # 一键健康体检
├── uninstall.sh            # 安全卸载脚本
├── config/
│   ├── AGENTS.md           # 自动执行路由规范（通用脱敏版）
│   └── templates/          # MEMORY / USER / IDENTITY 纯净起始模板
├── agent-phase1/           # 核心 Python CLI 引擎、7 个 Layer A 技能、evals 与 80 项测试
├── custom-skills/          # 4 个预置 Layer B 通用增强技能
├── github-skills/          # Layer C 技能目录示例（可替换为自定义 JSON 目录）
├── docs/agent-strategy.md  # 可靠 Agent 架构设计参考
└── scripts/verify_install.py
```

## 开源协议

本项目基于 [MIT License](LICENSE) 开源。
