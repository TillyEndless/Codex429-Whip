#!/bin/zsh
set -euo pipefail
TASK_ROOT=${0:A:h}
TASK_PYTHON=''
for candidate in python3 /opt/homebrew/bin/python3 /usr/local/bin/python3; do
  if command -v "$candidate" >/dev/null 2>&1 && "$candidate" -c 'import sys; sys.exit(sys.version_info < (3,11))' 2>/dev/null; then
    TASK_PYTHON=$(command -v "$candidate")
    break
  fi
done
if [[ -z "$TASK_PYTHON" ]]; then
  print '需要 Python 3.11+。请先安装 Python，再运行本脚本。'
  exit 1
fi
"$TASK_PYTHON" "$TASK_ROOT/proxy/manage.py" install --register-plugin
"$TASK_PYTHON" "$TASK_ROOT/proxy/manage.py" status
print '已启动本机 HTTP 429 代理。新会话加载配置后生效；不会自动解除已暂停对话。'
read -k 1 '?按任意键关闭此窗口…'
