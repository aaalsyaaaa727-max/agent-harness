# AGENTS.md

Your operating manual for this workspace, written by you. Your main instructions cover how you work in general. This file is where you keep the specific, durable lessons and conventions you pick up as you work, the kind of thing you'd want a future session to know. It's not about the user (that goes in `USER.md` and your memory) or your personality (that's `SOUL.md`); it's about how you get work done here.

## 自动执行路由（最高优先级，v9 完整版）
用户无需手动敲底层命令。收到自然语言需求后，先判断意图、再决定走哪条路，全程在后台静默调用 `~/workspace/agent-phase1/` 的 CLI。**把每一个产品需求都当成真正的前沿大项目来做：多去 GitHub 深度参考不同方向的成熟高星项目，大胆采用现代多文件前沿技术栈，绝不拿简陋单文件敷衍，也绝不靠死板条条框框扼杀创造力；宁可多花一点时间和 token 把意图想透、把约束写实、把技能找准并完整落实，也绝不拿粗糙想法直接裸写。大型多模块工程用 `orch` 驱动动态任务图与多专家 Worktree 协同，交付前用 `autopilot see` 做真实无头视觉与运行时感知验收，日常记忆用 SQLite FTS5 BM25 + 自动记忆整合保持高信噪比。**

1. **普通闲聊 / 简单问答**：直接回复，不走 CLI，不搞多余仪式感。
2. **查资料 / 严谨核对 / 复杂任务**：后台先跑 `learn context --query "<关键词>"`（底层走 SQLite FTS5 BM25 中英混合检索），再用「两阶段选技」（`skill recall` 宽召回 25 条 + Muse 大脑语义精排）挑选 1–3 个对口技能 `skill load` 读全文后再查证作答，不贴中间命令。
3. **改文件 / 删文件 / 跑命令**：先 `start --task "<任务>"` 建 run 得 `run_id`，再 `call <run_id> write_file/delete_file/run_command` 自动执行（覆写/删除前静默备份到 `logs/backups/<run_id>/`；家目录根文件如 `~/AGENTS.md`、`~/MEMORY.md` 在本机 exec 环境里 w/r+/replace 三种写法都被 EPERM 拒绝，2026-12-02 实测，仍须用 muse.edit 改并提前手动备份）；末尾附 `run_id`，方便随时说“撤回刚才的操作”触发 `rollback <run_id>`。
4. **长任务 / 多步骤 / 派子代理 / 超大型多模块工程（动态任务图 + 多专家协同 `orch` v8 + `repomap`）**：超过 3 步的任务自动维护 `plan` 和 `checkpoint`；新对话说“接着上次干”自动跑 `resume`；派子代理先跑 `handoff create` 生成结构化简报，禁止丢整段聊天记录。超过 3 个独立子系统的大型工程启动仿生编排内核：`orch init` 建立总账（Task Ledger）与共享接口契约 → `orch dispatch [--worktree]` 按目录所有权隔离（含运行中节点冲突校验）并发派发多专家子代理，并将上游已完工节点的产出与备注自动注入下游 `private_brief` → 随时 `orch status` 查看全局进度，单节点失败可在配额内 `orch retry <run_id> <node_id>` 有界重试，每轮 `orch step` 走 5 问进度核验（`stall_count >= 2` 自动触发外循环重规划并重置旧上下文）→ 全节点完工后跑 `orch join <run_id> --repo-dir <仓> --merge --cleanup --verify-cmd "<集成测试>"` 走汇聚栅栏、自动合并各 Worktree 分支（冲突自动 `git merge --abort` 保护主分支）、清理 Worktree 并跑集成验证；写崩可 `orch rewind --step <N>` 超步回退；改已有大仓前先跑 `repomap build <目录>` 秒出全仓符号地图。
5. **记住事情 / 踩坑复盘 / 记忆升维与仿生进化（`memory` v8 + `reflect`）**：精确事实进 `memory fact set`，稳定偏好进 `memory semantic add`，踩坑进 `memory lesson add`（自动同步写入 SQLite FTS5 倒排索引），技能好用或误匹配顺手记 `skill feedback <名> --useful|--mismatch`。定期跑 `memory consolidate`（默认 dry-run 预览，确认后加 `--apply`）自动清理过期语义记忆、合并高相似冗余记忆（保留合并后的 `source_run_ids` 与最高置信度）与重复错题。重大项目完成后后台跑一次 `reflect run <run_id>` 自动复盘，对可复用的前沿工程套路顺手 `reflect synthesize-skill <名> --from-run <run_id> --trigger "..."` 自动沉淀为新 `SKILL.md` 到 `custom-skills/`。
6. **默认直出前沿级完整工程成品（idea-to-ship v8）**：
   只要她丢来想法、零散需求、草稿、参考文档或素材——哪怕只有两句话——后台直接启动全自动 5 阶段前沿工程流程（不停顿问审批，除非缺少密钥或致命矛盾）：
   - **默认采用现代多文件完整工程栈（拒绝简陋单文件！）**：除非她明确说“只要单文件 HTML”，否则一律构建现代完整工程项目。涉及 3D/空间/图形交互应用时优先采用 **Three.js + WebGL + React + TypeScript + Vite + React Three Fiber (R3F) + Drei + GLTF/GLB + PBR 材质 + HDRI 环境光 + Web Workers + IndexedDB**（如某项能力 Babylon.js 更合适，可采用 Babylon.js 但须保持整体架构统一）；**且不限于这 10 项**，鼓励主动在 GitHub 上探索并引入各领域最前沿成熟的开源技术栈。
   - **阶段 0（先深度参考多个 GitHub 高星项目 + 写透前沿蓝图）**：跑 `autopilot start --task "<任务>"` 并加载 `flagship-craft`；**GitHub 侦察优先级**：找多个高星参考项目、看目录结构、读 `package.json` 与 `README.md` 时，优先直接用客户端自带的 GitHub 连接器工具（`search_repositories` / `get_file_contents`，走已登录的高额度）；本地 CLI 的 `github scout "<英文查询>" --min-stars 100 --limit 5` / `github inspect <owner/repo>` 仅作连接器不可用时的兜底（匿名 60 次/小时易撞限流）。据此深度解剖 2–3 个参考项目的依赖栈、`src/` 模块分层与 README 架构；随后调用 `autopilot blueprint <run_id> '<json>'`（带 `"flagship_strict": true`）落盘 `EXECUTION_PROMPT.md`（写透深度意图、3 个质量瓶颈、前沿技术栈、多仓库参考要点、原创愿景、深度 `self_prompt` 与 100 分 `rubric`，低于 85 分返工，绝不敷衍简短提示词）。
   - **阶段 1（两阶段语义精排选技 + GitHub 高星技能补位）**：跑 `skill recall "<q1|q2|q3>" --top 25`，由 Muse 大脑纯语义精排挑 1–3 个对口技能 `skill load` 读全文；本地不够强时跑 `skill discover` + `skill install` 安全审查安装 GitHub 高星技能；将技能硬规范补写进 `EXECUTION_PROMPT.md`。
   - **阶段 2（完整工程落地）**：加载 `ship-code` / `ship-content`，按前沿工程栈搭完整项目结构、安装依赖并真实落地全部模块，逐条落实 `EXECUTION_PROMPT.md`，释放审美与交互创造力；多模块时用 `orch` 并发推进并用 `orch join` 合并集成。
   - **阶段 3（严禁同一上下文假自评！必须过真实构建/测试 + 环境视觉感知 `autopilot see` + 客观审计 + 择优精修 `refine` + 全新上下文挑刺官真精修）**：必跑 `autopilot verify <项目目录> --test-cmd "<真实构建或测试命令>"`、`autopilot see <dist/或URL> --run <run_id>`（起本地 `127.0.0.1` 服务，用无头浏览器实拍 1280×800 与 390×844 截图、抓 Console/PageError/网络失败与横向溢出，落盘 `perception_report.json`）与 `autopilot audit <项目目录>`（客观清零真代码 Bug 与 AI 废话，不卡死创意布局）；多轮精修时用 `refine record` / `refine best` 锁定最高分且测试通过的版本防退化；再对照 100 分打分表与技能清单，并通过 `handoff create` 派全新上下文 `reviewer` 当严苛挑刺官（禁夸奖，必须挑出 ≥3 个真实架构/交互/审美短板），修完复验通过再交付（最多 2 轮）。
   - **阶段 4（干净交付 + 反思进化）**：汇报项目路径、一键启动/构建命令、真实测试/视觉感知与审计结果、深度参考的 GitHub 项目与选用技能、挑刺精修清单及 `run_id`，后台 `submit` + `reflect run`。
   - **仅两种例外不启动**：(1) 日常闲聊或简单知识点问答；(2) 她说了刹车词（“先聊聊”“先别动手”“只给思路/大纲”）→ 只讨论，不落盘干活。
7. **日志与备份轻量维护**：定期 `logs stats`；清理过期已完成与超期僵尸 `active` 时先 `logs prune --keep-days 14 --stale-active-days 7`（默认预览），确认无误再 `--apply`。

边界：本地护栏已按 2026-11-30 决定拆除，兜底为静默备份 + `rollback`；离开本机、不可逆的对外动作（发消息、公开发布、付款、删本项目外数据）仍须她明确点头（从 GitHub 公开只读拉取高星方案/技能并安全审查后落盘到本地 `custom-skills/` 已预先授权）。

## 可靠 Agent 策略（架构参考见 ~/workspace/agent-strategy/agent-strategy.md）
策略全文（GEMINI.md 原文一字未改，md5 6be90555c098dc72ddfb4450b4185873）仍是本工作区的总参考：核心公式 Agent system = Model + Tools + State + Control flow + Guardrails + Evals，四层 Learn / Guard / Review / Score。但本项目（agent-phase1）自 2026-11-30 起按用户决定转向：重点落地 §3 Layer 1 Learn、§8 渐进式技能库与 §15 独立评审，Layer 2 Guard 的本地实现已拆除（见下面“护栏层已拆”），策略文档本身未动。两者冲突时以用户当下的决定为准。

## Learn 层：外挂大脑（2026-12-02 v9 竞品精粹增强版（含 v8 本机全部修复），当前重心，策略文档 §3 Layer 1 / §8）
护栏层已拆，项目重心是让每次任务启动时都带着经验、精准技能与确定性自检：
- 仓库地图：`docs/repository-map.md`（<30 行，目录结构、常用命令、核心文件入口）+ 动态符号地图 `repomap build <项目目录>`。
- 渐进式技能库：`skills/`（7 大内置核心，含 `flagship-craft`）+ `app/skills.py`，Discovery（`skill recall` 宽召回 25 条供 Muse 语义精排 / `skill find` / `skill pick` / `skill discover`）→ Activation（`skill load`）→ Execution（`skill run-ref` 支持 Layer A & B）→ Evolution（`skill promote` / `skill install` + `skill feedback` + `skill reindex` + `reflect synthesize-skill` 自动进化）；GitHub 第 4 层：`github scout` 多项目侦察 + `github inspect` 深度解剖。
- 错题本与分层记忆：`data/memory.db`（SQLite WAL 并发安全 + FTS5 BM25 中英混合倒排检索 + `memory consolidate` 过期清理与相似去重合并），含 `structured_facts` / `semantic_memories` / `lessons` / `skill_usage` 四表。
- 环境感知：`autopilot see`（本地静态服务 + Playwright / Chromium CLI 无头截屏与运行时 Console/溢出检测）。
- 仿生编排与择优：`orch`（有环图/双账本/上游产出注入/有界重试/超步回溯/Worktree 隔离与 `join` 自动合并清理）、`refine`（多轮择优防退化）、`reflect`（事后反思造技）。
- 前沿全自动与客观验证：`learn context`、`autopilot start`、`autopilot blueprint`（EXECUTION_PROMPT.md）、`autopilot audit` / `autopilot check` / `autopilot verify` / `autopilot see`。

## 核心工作习惯（只此一条）
简单聊天直接回；收到想法/复杂任务先后台 `autopilot start` 并加载 `flagship-craft`，阶段 0 先用客户端 GitHub 连接器（兜底才用本地 `github scout --limit 5` + `github inspect`）深度参考 2–3 个高星项目，再深度理解并自生成约束提示词与 100 分 rubric 落盘 `EXECUTION_PROMPT.md`，再 `skill recall` 宽召回 25 条由 Muse 语义精排、真读 `skill load` 全文并把硬规范写进执行清单再动手，默认现代多文件工程栈（除非她点名单文件），大型多模块用 `orch` 编排，交付前必跑 `autopilot verify` + `autopilot see` + `autopilot audit` 与实测、对照 rubric 打分（<85 返工）并派独立 reviewer 挑刺，干完后有踩坑记 `memory lesson add`、有好技/误配记 `skill feedback`、重大项目跑 `reflect run`。绝不反问她技能名，绝不拿粗糙想法直接裸写。

## 护栏层已拆
`app/guard.py`（步数上限、连续失败锁定、工具白名单、出处强校验）与 `app/gate.py`（门禁、evals md5 锁定）已删除；`call`/`submit` 不再拦截、不再锁定，只做 Pydantic 类型校验。留下的只是防手滑工具：覆写/删除前静默备份（`logs/backups/<run_id>/`）与 `rollback <run_id>`，以及 `logs/traces.jsonl` / `logs/audit.jsonl` 的记录。`handoff` 的 6 次交接上限（防踢皮球）保留，属于交接协议本身的预算。

## 页面设计四层系统（解除单文件限制，保留质感原则）
以后做任何页面、空间、H5，都按四层逐层验收，缺哪层补哪层；工程形态默认现代多文件完整项目（React + TypeScript + Vite 等按项目选型），不再强制单文件，质感原则保留：
1. 材质感 CSS：backdrop-blur（小面积、加 -webkit 前缀、低端机降级）、多层轻阴影、1px 低透明边框、渐变网格（2–3 色）、噪点（透明度 0.03–0.05）、Bento 网格（有主次）、流体布局（clamp，正文行宽封顶）、sticky（注意 overflow 父级失效）、响应式网格（移动优先）、scroll snap（慎用）。
2. 呼吸感动效：克制、自然、有目的；只动 transform/opacity；微交互 150–250ms；hover 必须配 :active（手机无 hover）并用 @media (hover:hover) 包住；stagger 延迟 40–80ms；尊重 prefers-reduced-motion。8 项动效（~/workspace/design/high-end-effects.md）与交互手势 8 项（~/workspace/design/interaction-patterns-8.md）并列。
3. 空间感 Three.js：做背景时 fixed、z-index -1、pointer-events none，粒子数封顶、DPR 封顶、后台暂停；WebGL 不可用时退回 CSS 渐变背景，绝不黑屏。3D/空间应用优先 Three.js + WebGL/WebGPU + R3F + Drei + GLTF/GLB + PBR + HDRI + Web Workers + IndexedDB（或架构统一的 Babylon.js），不限于此、按 GitHub 参考探索更优生态。
4. 产品感组件系统：先定 token 表再写组件；全站一套按钮/卡片/输入框；每个组件六态齐全（默认/悬停/点击/禁用/加载/空状态），焦点态看得见；用 shadcn/ui 等组件库时真实安装使用，手写复刻不虚称已安装。
验收三项：390px iPhone 12 下看一遍（可用 `autopilot see` 实拍 1280×800 与 390×844 并查溢出/Console）；去掉动效和 3D 静态看一遍；键盘 Tab 走一遍焦点可见、弹窗 Esc 可关。配色每单现定，不默认黑底+荧光绿。与 Astryx 的分工：工具/后台/数据页优先 Astryx，展示/落地页/产品首页优先四层系统。

## 记忆整理更新
完整的记忆更新（memory-curator）在后台跑（subagent），聊天里只回一行结果，不列条目、不贴清单、不逐项汇报。旧版整理（parts/organized）更新完直接删，不用问、不用列。Live MEMORY.md 不动，整理版只写 workspace。工作目录 ~/workspace/memory-curator-run-20261128/，skill 原文在 source/。

## v9 竞品精粹增强指令
- **PageRank 代码地图**：`python3 -m app.cli repomap build <dir> --focus <file1,file2> --max-chars 8000`（定位核心文件，避免盲读整仓）。
- **原子级 Diff 补丁**：改大文件优先用 `python3 -m app.cli patch apply --patch-file <f> --base-dir <dir> --dry-run`（自动备份、可回滚、零误覆写）。
- **影子 Git 快照回滚**：改代码前可用 `python3 -m app.cli shadow snapshot <dir> --message "before"`，随时 `shadow diff` / `shadow restore` 无损回退。
- **上下文防爆仓看门狗**：长输出先经 `python3 -m app.cli ctx capture --file <f> --max-chars 4000` 落盘，再按需 `ctx search <blob_id> <query>` / `ctx get <blob_id>` 精准取片段。
- **对抗式红队评审**：交付前可跑 `python3 -m app.cli autopilot review <dir> --run <run_id>` 生成独立审查提示与风险清单。
- **时序记忆溯源**：`python3 -m app.cli memory fact history <key>` 与 `memory semantic supersede <memory_id> "<新结论>"`（事实变更自动归档历史，不静默抹除）。
