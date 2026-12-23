#!/usr/bin/env sh
set -u

script_path="$0"
if command -v readlink >/dev/null 2>&1; then
    resolved="$(readlink -f "$script_path" 2>/dev/null || true)"
    if [ -n "$resolved" ]; then
        script_path="$resolved"
    fi
fi
root="$(CDPATH='' cd -- "$(dirname -- "$script_path")" && pwd -P)"
python="$root/.venv/bin/python"

if [ ! -x "$python" ]; then
    printf '%s\n' '未找到项目虚拟环境，请按项目说明在源码根目录准备 .venv 后再启动。' >&2
    exit 1
fi

if ! "$python" -I -S -c "import sys; sys.exit(sys.version_info < (3, 14))"; then
    printf '%s\n' '项目虚拟环境不可用，请确认使用 Python 3.14 或更新版本。' >&2
    exit 1
fi

TRADEDAG_LAUNCHER=1
export TRADEDAG_LAUNCHER
while true; do
    "$python" -X utf8 "$root/main.py" "$@"
    exit_code=$?
    if [ "$exit_code" -eq 75 ]; then
        continue
    fi
    exit "$exit_code"
done
