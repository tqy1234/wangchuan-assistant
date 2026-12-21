#!/bin/bash
set -eu
cd "$(dirname "$0")/.."
for python in "$PWD/.venv/bin/python" "$HOME/anaconda3/bin/python" python3; do
    if "$python" -I -c 'import sys; sys.path.insert(0, "backend/src"); import wangchuan_research.mac_inbox' 2>/dev/null; then
        exec "$python" -I -c 'import sys; sys.path.insert(0, "backend/src"); from wangchuan_research.mac_inbox import main; main()' "$@"
    fi
done
echo "未找到支持 Tk 的 Python，请检查项目环境或本机 Anaconda。" >&2
exit 1
