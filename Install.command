#!/bin/zsh
set -euo pipefail
TASK_ROOT=${0:A:h}
if ! command -v python3 >/dev/null; then
  print '需要 Python 3。可将整个文件夹交给 Codex 按 README.md 安装。'
  exit 1
fi
python3 "$TASK_ROOT/scripts/manage.py" install --register-plugin --start
print '完成。菜单栏出现 429 ↻ 后，请按系统提示授权辅助功能。'
read -k 1 '?按任意键关闭此窗口…'
