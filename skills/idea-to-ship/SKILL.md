# idea-to-ship (v6 前沿工程与多仓库深度参考全自动版)

Trigger: 收到任何想法、文档、草稿、需求或素材时默认启动，把它当成真正的大项目来做：多仓库深度参考 GitHub 成熟前沿方案 → 选定现代工程技术栈 → 语义精排选技 → 完整工程落地与独立挑刺精修。

## 核心原则

1. **拒绝简陋单文件敷衍**：默认按完整现代多文件工程项目构建（如 React + TypeScript + Vite，3D/空间类优先 Three.js / WebGL / R3F / Drei / GLTF / PBR / HDRI / Web Workers / IndexedDB 或架构统一的 Babylon.js，不限于此，按领域探索最前沿生态）；只有用户明确点名“单文件 HTML”时才做单文件。
2. **多参考、重创造、不套死模板**：不靠死板版式规则束缚发挥，而是深入研究 2–3 个不同方向的 GitHub 高星项目（读透 `package.json`、`src/` 分层与 README），吸收精华后做原创高水准设计。**GitHub 侦察优先级（2026-12-02 用户定）**：优先直接用客户端自带的 GitHub 连接器工具（`search_repositories` / `get_file_contents`，走已登录的高额度）；本地 CLI 的 `github scout` / `github inspect` 仅作连接器不可用时的兜底（匿名 60 次/小时易撞限流）。
3. **两阶段语义选技**：用 `skill recall --top 25` 宽召回 + Muse 大脑纯语义精排挑出 1–3 个真正对口的技能；本地不够强时用 `skill discover` + `skill install` 安全审查安装 GitHub 高星技能。
4. **严禁同一上下文假自评**：用 `autopilot verify`（真实构建/测试）+ `autopilot audit`（客观代码 Bug 审计）守底线，并派全新上下文 `reviewer` 挑出 ≥3 个真实短板完成一轮精修。

## 不用时（仅有的两种例外）

1. 明显的日常闲聊或简单知识点问答：直接回复。
2. 用户明确说了刹车词（“先聊聊”“先别动手”“只给思路/大纲”）：只讨论，不落盘干活。

## 5 阶段前沿工程全自动流程

### 阶段 0：深度意图拆解 + 多仓库 GitHub 深度侦察 + 前沿架构蓝图
1. 后台跑 `autopilot start --task "<任务>"`，强制加载 `flagship-craft`。
2. **先去 GitHub 找多个不同参考项目并深度解剖**（优先级：客户端 GitHub 连接器优先，本地 CLI 仅兜底）：
   - 优先用连接器 `search_repositories` 检索多个高星参考项目（必要时换角度多搜一轮），再用 `get_file_contents` 看目录结构、读 `package.json`/`pyproject.toml` 与 `README.md`；
   - 挑出 2–3 个最优质、不同风格的参考仓库，完整看清它们的依赖技术栈、`src/` 模块目录结构与 README 架构设计；
   - 仅当连接器不可用时，才改跑本地 CLI `github scout "<英文查询1>" --min-stars 100 --limit 5` + `github inspect <owner/repo>` 兜底。
3. 融合多项目精华，调用 `autopilot blueprint <run_id> '<json>'`（带 `"flagship_strict": true`），完整写清 `deep_intent`、`quality_bottlenecks`（3 个）、`tech_stack_and_architecture`、`github_deep_refs`、`product_vision`、`aesthetic_direction`、`interaction_choreography`、`anti_slop_rules`、≥120 字深度 `self_prompt`、`skill_queries`/`github_queries` 与 100 分 `rubric`（`pass_score` 默认 85，低于 85 返工），落盘 `EXECUTION_PROMPT.md`。

### 阶段 1：宽召回语义精排选技 + GitHub 高星技能补位
- 跑 `skill recall "<q1|q2|q3>" --top 25`，由 Muse 大脑纯语义精排挑 1–3 个技能并 `skill load` 读全文；本地无高匹配时用 `skill discover` + `skill install` 安全安装 GitHub 高星技能。

### 阶段 2：完整现代工程项目落地
- 加载 `flagship-craft` + `ship-code`/`ship-content`，按选定的前沿技术栈搭完整工程骨架、安装依赖、实现核心模块（渲染/Worker/存储/状态/交互/动效等全部真实落地，零占位符）。

### 阶段 3：真实构建测试 + 客观审计 + 全新上下文挑刺精修
1. 跑 `autopilot verify <项目目录> --test-cmd "<真实构建或测试命令，如 npm run build / pytest>" --run <run_id>` 与 `autopilot audit <项目目录> --run <run_id>`。
2. 通过 `handoff create` 派全新上下文 `reviewer` 当严苛挑刺官（严禁夸奖，强制挑出 ≥3 个架构、交互或审美短板），Muse 全部修复并复验通过。

### 阶段 4：干净交付与闭环进化
- 汇报：完整项目路径 + 一键安装启动命令 + 真实构建/测试与审计结果 + 参考的 GitHub 高星项目与选用技能 + 挑刺精修清单 + `run_id`。
- 交付后 `submit`，顺手记 `skill feedback` 与（如有踩坑）`memory lesson add`。
