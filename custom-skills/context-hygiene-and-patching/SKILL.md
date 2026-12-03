---
name: context-hygiene-and-patching
description: 大仓库上下文防爆窗与精确编辑工作流：PageRank RepoMap 定位枢纽、Shadow Git 打快照、apply_patch 局部锚点修改、ctx FTS5 外置长日志。
---
# 大仓上下文卫生与精确编辑工作流

1. **先看图再读文件**：修改陌生大仓前，先跑 `repomap build <目录> --focus <目标文件> --max-chars 6000`，只读高 PageRank 核心文件，避免盲目全仓通读。
2. **先打影子快照再大改**：执行跨文件重构前跑 `shadow snapshot <目录> --message "before refactor"`，随时用 `shadow diff` 检查改动或 `shadow restore` 一键回退，绝不污染项目真实 `.git`。
3. **大文件用局部补丁**：优先用 `patch apply` 做上下文锚点修改；若报 `hunk_ambiguous`，补充前后上下文行重试，绝不盲目覆写整文件。
4. **长日志进防爆窗**：构建或测试输出超过 4KB 时用 `ctx capture` 外置到 SQLite FTS5，只看自动提取的 `error_lines`，按需 `ctx search` / `ctx get` 精准抽行。
