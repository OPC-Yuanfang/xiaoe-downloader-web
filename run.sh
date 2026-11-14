#!/usr/bin/env sh
set -eu
cd "$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)"
if [ -x .venv/bin/python ]; then
  exec .venv/bin/python -m webapp.server "$@"
fi
if command -v python3 >/dev/null 2>&1; then
  exec python3 -m webapp.server "$@"
fi
printf '%s\n' '请先安装 Python 3.10 或更新版本。' >&2
exit 1
