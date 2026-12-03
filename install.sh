#!/usr/bin/env bash
set -euo pipefail

# ==============================================================================
# Agent Harness v9 (Open-Source Edition) — 一键安装脚本
# 用法：
#   bash install.sh                          # 默认安装到当前 $HOME
#   bash install.sh --target-home /tmp/test  # 指定安装根目录（适合隔离测试）
#   bash install.sh --no-venv                # 不建虚拟环境，直接使用系统 python3
# ==============================================================================

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
TARGET_HOME="$HOME"
NO_VENV=0

while [[ $# -gt 0 ]]; do
  case "$1" in
    --target-home)
      TARGET_HOME="$2"
      shift 2
      ;;
    --no-venv)
      NO_VENV=1
      shift
      ;;
    -h|--help)
      sed -n '3,9p' "$0"
      exit 0
      ;;
    *)
      echo "未知参数: $1" >&2
      exit 2
      ;;
  esac
done

mkdir -p "$TARGET_HOME"
TARGET_HOME="$(cd "$TARGET_HOME" && pwd)"
STAMP="$(date +%Y%m%d%H%M%S)"
BACKUP_DIR="$TARGET_HOME/.agent-harness-backup-$STAMP"

echo "================================================================"
echo "  Agent Harness v9 一键安装程序（开源纯净版）"
echo "  目标目录: $TARGET_HOME"
echo "================================================================"

if ! command -v python3 >/dev/null 2>&1; then
  echo "[错误] 未找到 python3，请先安装 Python 3.10+" >&2
  exit 1
fi
PY_VER="$(python3 -c 'import sys; print(f"{sys.version_info.major}.{sys.version_info.minor}")')"
python3 -c 'import sys; assert sys.version_info >= (3, 10), f"需要 Python >= 3.10，当前为 {sys.version}"'
echo "[1/5] Python 检查通过: Python $PY_VER"

echo "[2/5] 部署核心引擎、内置技能与架构文档..."
python3 - "$SCRIPT_DIR" "$TARGET_HOME" "$BACKUP_DIR" << 'PYCOPY'
import filecmp, shutil, sys
from pathlib import Path

repo = Path(sys.argv[1])
home = Path(sys.argv[2])
bak_root = Path(sys.argv[3])

def sync_tree(src_root: Path, dst_root: Path) -> int:
    n = 0
    for src in src_root.rglob("*"):
        if any(p in ("__pycache__", ".pytest_cache", ".venv") for p in src.parts):
            continue
        rel = src.relative_to(src_root)
        dst = dst_root / rel
        if src.is_dir():
            dst.mkdir(parents=True, exist_ok=True)
        else:
            dst.parent.mkdir(parents=True, exist_ok=True)
            if dst.is_file() and not filecmp.cmp(src, dst, shallow=False):
                bak = bak_root / dst.relative_to(home)
                bak.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(dst, bak)
            shutil.copy2(src, dst)
            n += 1
    return n

def copy_file(src: Path, dst: Path, overwrite: bool = True) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.is_file():
        if not overwrite:
            return
        if not filecmp.cmp(src, dst, shallow=False):
            bak = bak_root / dst.relative_to(home)
            bak.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(dst, bak)
    shutil.copy2(src, dst)

c1 = sync_tree(repo / "agent-phase1", home / "workspace/agent-phase1")
c2 = sync_tree(repo / "custom-skills", home / "workspace/custom-skills")
c3 = sync_tree(repo / "github-skills", home / "workspace/github-skills")
copy_file(repo / "docs/agent-strategy.md", home / "workspace/agent-strategy/agent-strategy.md")
copy_file(repo / "config/AGENTS.md", home / "AGENTS.md")

# 仅在目标不存在时初始化个人记忆模板（绝不覆盖用户已有记忆）
copy_file(repo / "config/templates/MEMORY.template.md", home / "MEMORY.md", overwrite=False)
copy_file(repo / "config/templates/USER.template.md", home / "USER.md", overwrite=False)
copy_file(repo / "config/templates/IDENTITY.template.md", home / "IDENTITY.md", overwrite=False)
print(f"    已部署 {c1 + c2 + c3 + 2} 个核心文件到 {home}")
PYCOPY

AP_DIR="$TARGET_HOME/workspace/agent-phase1"
PY_BIN="python3"
if [[ "$NO_VENV" -eq 0 ]]; then
  echo "[3/5] 配置 Python 运行环境 ($AP_DIR/.venv)..."
  if python3 -m venv "$AP_DIR/.venv" >/dev/null 2>&1; then
    VENV_PY="$AP_DIR/.venv/bin/python"
    if "$VENV_PY" -c "import pydantic, pytest" >/dev/null 2>&1; then
      PY_BIN="$VENV_PY"
    elif "$VENV_PY" -m pip install -q --no-input -r "$AP_DIR/requirements.txt" >/dev/null 2>&1; then
      PY_BIN="$VENV_PY"
    else
      rm -rf "$AP_DIR/.venv"
      if python3 -m venv --system-site-packages "$AP_DIR/.venv" >/dev/null 2>&1 && "$AP_DIR/.venv/bin/python" -c "import pydantic, pytest" >/dev/null 2>&1; then
        PY_BIN="$AP_DIR/.venv/bin/python"
      else
        rm -rf "$AP_DIR/.venv"
        echo "    [提示] 离线环境且未能在 venv 内装 pytest，回退使用系统 python3。"
        PY_BIN="python3"
      fi
    fi
  else
    rm -rf "$AP_DIR/.venv"
    echo "    [提示] 当前系统未安装 python3-venv，自动回退使用系统 python3。"
  fi
else
  echo "[3/5] 已按 --no-venv 使用系统 python3。"
  if ! python3 -c "import pydantic, pytest" >/dev/null 2>&1; then
    python3 -m pip install -q --no-input -r "$AP_DIR/requirements.txt"
  fi
fi
echo "    使用解释器: $PY_BIN"

echo "[4/5] 初始化纯净 SQLite 记忆库（FTS5 + v9 时序表）与快捷命令..."
HOME="$TARGET_HOME" AGENT_MEMORY_DB="$AP_DIR/data/memory.db" \
  "$PY_BIN" -c "import sys; sys.path.insert(0, '$AP_DIR'); from app import memory; memory.init_db(); print('    memory.db initialized cleanly')"

mkdir -p "$TARGET_HOME/bin"
cat << EOF > "$TARGET_HOME/bin/agent-cli"
#!/usr/bin/env bash
cd "$AP_DIR" && exec "$PY_BIN" -m app.cli "\$@"
EOF
chmod +x "$TARGET_HOME/bin/agent-cli"

cp -p "$SCRIPT_DIR/doctor.sh" "$AP_DIR/doctor.sh"
cp -p "$SCRIPT_DIR/scripts/verify_install.py" "$AP_DIR/verify_install.py"
chmod +x "$AP_DIR/doctor.sh"

echo "[5/5] 运行安装后全量自动化验收..."
"$PY_BIN" "$SCRIPT_DIR/scripts/verify_install.py" "$TARGET_HOME" "$PY_BIN"

echo ""
echo "================================================================"
echo "  Agent Harness v9 安装完成且全部验收通过！"
echo "  - 核心目录: $AP_DIR"
echo "  - 快捷命令: $TARGET_HOME/bin/agent-cli <subcommand>"
echo "  - 随时体检: bash $AP_DIR/doctor.sh"
if [[ -d "$BACKUP_DIR" ]]; then
  echo "  - 旧文件备份: $BACKUP_DIR"
fi
echo "================================================================"
