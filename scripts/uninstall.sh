#!/usr/bin/env bash
# ResearchDataHub 卸载脚本（macOS / Linux）。
#
# 默认只打印将删除的内容，不执行；确认后加 --yes。
# 绝不删除研究数据：状态根（默认 ~/.rdh）始终保留。
#
# 用法：
#   ./scripts/uninstall.sh          # 预览
#   ./scripts/uninstall.sh --yes    # 删除仓库内 .venv
#   ./scripts/uninstall.sh --yes --root /data/rdh   # 同时打印该状态根的位置

set -euo pipefail

REPO_ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
VENV="$REPO_ROOT/.venv"
ROOT="$HOME/.rdh"
CONFIRM=0

while (( $# > 0 )); do
  case "$1" in
    --yes)  CONFIRM=1 ;;
    --root) [[ $# -ge 2 ]] || { echo "--root needs a path" >&2; exit 2; }; ROOT="$2"; shift ;;
    -h|--help) sed -n '2,12p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) echo "unknown argument: $1" >&2; exit 2 ;;
  esac
  shift
done

echo "== ResearchDataHub 卸载 =="
echo "  将删除 : $VENV"
echo "  会保留 : $ROOT（研究数据、Manifest、凭据）"
echo "  会保留 : $HOME/.claude/skills、$HOME/.codex/skills 中由其他方式安装的内容"

if (( CONFIRM == 0 )); then
  echo ""
  echo "这是预览。确认删除请重新运行：./scripts/uninstall.sh --yes"
  exit 0
fi

if [[ -d "$VENV" ]]; then
  rm -rf -- "$VENV"
  echo "已删除虚拟环境：$VENV"
else
  echo "虚拟环境不存在，无需删除：$VENV"
fi

echo ""
echo "如需移除 Agent Skills，请运行："
echo "  bash scripts/install_skills.sh --uninstall"
echo "如需彻底删除研究数据（不可恢复），请自行确认后执行："
echo "  rm -rf -- \"$ROOT\""
