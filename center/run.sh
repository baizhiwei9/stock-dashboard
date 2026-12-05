#!/bin/bash
# stock-center 服务型入口（uvicorn）。本地默认 10117；线上用 PORT 环境变量。
#
#   ASYNC_DASHBOARD_DIR=/srv/async-dashboard \
#   STOCK_CENTER_HOME=/data/stock-center \
#   DASHBOARD_TOKEN=... INGEST_TOKEN=... \
#   ./center/run.sh
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

if [ -n "${PYTHON:-}" ]; then
    PY="$PYTHON"
elif command -v python3 >/dev/null 2>&1; then
    PY=python3
else
    PY=python
fi

# 框架在仓库同级或 ASYNC_DASHBOARD_DIR；都没有时启动即报 ImportError，好排查
export PATH="$PATH:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"

exec "$PY" -m uvicorn center.server:create_center_app --factory \
    --host "${HOST:-0.0.0.0}" --port "${PORT:-10117}" --ws none
