#!/usr/bin/env bash
set -euo pipefail
TARGET_HOME="${1:-$HOME}"
echo "仅移除核心程序与快捷命令，保留个人记忆文件与备份。"
rm -rf "$TARGET_HOME/workspace/agent-phase1" "$TARGET_HOME/bin/agent-cli"
echo "已移除 $TARGET_HOME/workspace/agent-phase1 与 $TARGET_HOME/bin/agent-cli。"
