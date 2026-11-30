#!/usr/bin/env bash
# ResearchDataHub 安装脚本（macOS / Linux）。
#
# 只改动两处：仓库内 .venv，以及 RDH 状态根（默认 ~/.rdh）。不需要 sudo。
#
# 用法：
#   ./scripts/install.sh                 # 安装到 ./.venv，初始化 ~/.rdh
#   ./scripts/install.sh --dry-run       # 只打印将执行的命令
#   ./scripts/install.sh --root /data/rdh
#   ./scripts/install.sh --no-sci        # 不安装 NetCDF 科学检查依赖
#   ./scripts/install.sh --no-skills     # 不安装 Agent Skills
#
# 退出码：0 成功；1 安装失败；2 参数/环境不满足。

set -euo pipefail

REPO_ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_ROOT"

PYTHON="${PYTHON:-python3}"
ROOT="$HOME/.rdh"
VENV="$REPO_ROOT/.venv"
EXTRAS="api,mcp,sci"
DRY_RUN=0
INSTALL_SKILLS=1

usage() {
  sed -n '2,16p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'
  exit "${1:-0}"
}

log()  { printf '%s\n' "$*"; }
die()  { printf '[ERROR] %s\n' "$*" >&2; exit 1; }

run() {
  if (( DRY_RUN )); then
    printf '  [dry-run] %s\n' "$*"
    return 0
  fi
  "$@"
}

while (( $# > 0 )); do
  case "$1" in
    --dry-run)   DRY_RUN=1 ;;
    --root)      [[ $# -ge 2 ]] || die "--root needs a path"; ROOT="$2"; shift ;;
    --python)    [[ $# -ge 2 ]] || die "--python needs a command"; PYTHON="$2"; shift ;;
    --no-sci)    EXTRAS="api,mcp" ;;
    --no-skills) INSTALL_SKILLS=0 ;;
    -h|--help)   usage 0 ;;
    *) die "unknown argument: $1" ;;
  esac
  shift
done

[[ -f "$REPO_ROOT/pyproject.toml" ]] || die "pyproject.toml not found; run from the RDH repository"
command -v "$PYTHON" >/dev/null 2>&1 || die "python not found: $PYTHON"

if ! "$PYTHON" - <<'PY'
import sys
raise SystemExit(0 if sys.version_info >= (3, 12) else 1)
PY
then
  die "RDH requires Python >= 3.12 (found: $("$PYTHON" -V 2>&1))"
fi

log "== ResearchDataHub 安装 =="
log "  仓库      : $REPO_ROOT"
log "  虚拟环境  : $VENV"
log "  状态根    : $ROOT"
log "  可选依赖  : $EXTRAS"
(( DRY_RUN )) && log "  DRY-RUN：不会写入任何文件"
log ""

if [[ ! -x "$VENV/bin/python" ]]; then
  log "-- 创建虚拟环境 --"
  run "$PYTHON" -m venv "$VENV"
fi

VENV_PY="$VENV/bin/python"
[[ -x "$VENV_PY" ]] || VENV_PY="$VENV/bin/python.exe"

log "-- 安装 RDH 与依赖 --"
run "$VENV_PY" -m pip install --upgrade pip
run "$VENV_PY" -m pip install -e ".[${EXTRAS}]"

log ""
log "-- 初始化状态目录与 Manifest --"
run "$VENV_PY" -m researchdatahub.cli.main init --root "$ROOT"

if (( INSTALL_SKILLS )); then
  log ""
  log "-- 安装 Agent Skills（Claude Code / Codex）--"
  if [[ -f "$REPO_ROOT/scripts/install_skills.sh" ]]; then
    if (( DRY_RUN )); then
      log "  [dry-run] bash scripts/install_skills.sh"
    else
      bash scripts/install_skills.sh || log "[WARN] Skills 安装未完成；可稍后手动执行：bash scripts/install_skills.sh"
    fi
  else
    log "  [WARN] 未找到 scripts/install_skills.sh，跳过"
  fi
fi

log ""
log "== 完成 =="
log "  体检      : $VENV/bin/rdh doctor --root \"$ROOT\""
log "  版本      : $VENV/bin/rdh version"
log "  查看 Agent: $VENV/bin/rdh agent list"
log "  注册 MCP  : $VENV/bin/rdh agent config --client claude"
log ""
log "  提示：若 rdh 不在 PATH 上，使用上面的绝对路径调用。"
