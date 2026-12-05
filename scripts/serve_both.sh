#!/bin/sh
# 两个页面一起起：stock（公开+私有板块）与 precious（私有任务），外加两个补同步 worker。
#
#   ./scripts/serve_both.sh start     起两个页面 + 两个 sync-worker
#   ./scripts/serve_both.sh stop
#   ./scripts/serve_both.sh status    两个页面的健康检查
#   ./scripts/serve_both.sh logs      看最近日志
#
# 环境变量（都有默认值）：
#   ASYNC_DASHBOARD_DIR   框架目录（不设则找 ../async-dashboard、../../async-dashboard）
#   PRECIOUS_ROOT         precious-task 目录，默认 ../precious-task
#   STOCK_PORT / PRECIOUS_PORT   默认 8790 / 8791
#   DASHBOARD_HOST        默认 0.0.0.0（局域网可访问）
#   ASYNC_DASHBOARD_PASSWORD  precious 页面口令；不设则读仓外 secrets.json 的 center.password
#   SYNC_INTERVAL         worker 轮询秒数，默认 60
set -e

ROOT=$(cd "$(dirname "$0")/.." && pwd)
PRECIOUS=${PRECIOUS_ROOT:-$ROOT/../precious-task}
STOCK_PORT=${STOCK_PORT:-8790}
PRECIOUS_PORT=${PRECIOUS_PORT:-8791}
HOST=${DASHBOARD_HOST:-0.0.0.0}
INTERVAL=${SYNC_INTERVAL:-60}
STATE_DIR="$ROOT/dashboard"
mkdir -p "$STATE_DIR"

if [ -z "$ASYNC_DASHBOARD_DIR" ]; then
  for c in "$ROOT/../async-dashboard" "$ROOT/../../async-dashboard"; do
    [ -d "$c/async_dashboard" ] && ASYNC_DASHBOARD_DIR=$c && break
  done
fi
export ASYNC_DASHBOARD_DIR
# 2026-12-05：CENTER 是 Async Dashboard 主 Server（本机 8791），不是 ingest 域。
# 原默认值 stock-dashboard.coze.site 只有 /api（指标入库），看板写接口 /api/v1/* 全 404。
export ASYNC_DASHBOARD_CENTER="${ASYNC_DASHBOARD_CENTER:-http://127.0.0.1:8791}"

start_one() {  # name dir adapter port
  name=$1; dir=$2; adapter=$3; port=$4
  pidf="$STATE_DIR/$name.pid"
  if [ -f "$pidf" ] && kill -0 "$(cat "$pidf")" 2>/dev/null; then
    echo "$name 已在运行 pid=$(cat "$pidf")"; return 0
  fi
  shift 4
  ( cd "$dir" && ASYNC_DASHBOARD_STATE="$STATE_DIR/$name.json" \
    nohup python3 "$adapter" serve --host "$HOST" --port "$port" \
      >>"$STATE_DIR/$name.log" 2>&1 & echo $! > "$pidf" )
  echo "$name 已启动 pid=$(cat "$pidf")  http://<本机IP>:$port/"
}

stop_one() {
  pidf="$STATE_DIR/$1.pid"
  if [ -f "$pidf" ]; then kill "$(cat "$pidf")" 2>/dev/null || true; rm -f "$pidf"; echo "$1 已停"; fi
}

case "$1" in
start)
  start_one stock "$ROOT" "case/_lib/async_dashboard_adapter.py" "$STOCK_PORT"
  if [ -d "$PRECIOUS/case/_lib" ]; then
    start_one precious "$PRECIOUS" "case/_lib/precious_dashboard.py" "$PRECIOUS_PORT"
  else
    echo "未找到 precious-task（$PRECIOUS），跳过第二页"
  fi
  # 两个仓各起一个补同步 worker：失败会按退避重试，成功用满配额就停
  for pair in "stock:$ROOT" "precious:$PRECIOUS"; do
    name=${pair%%:*}; dir=${pair#*:}
    [ -d "$dir/case/_lib" ] || continue
    adapter="case/_lib/async_dashboard_adapter.py"
    [ "$name" = "precious" ] && adapter="case/_lib/precious_dashboard.py"
    pidf="$STATE_DIR/$name-worker.pid"
    [ -f "$pidf" ] && kill -0 "$(cat "$pidf")" 2>/dev/null && continue
    ( cd "$dir" && ASYNC_DASHBOARD_STATE="$STATE_DIR/$name.json" \
      nohup python3 "$adapter" sync-worker --interval "$INTERVAL" \
        >>"$STATE_DIR/$name-worker.log" 2>&1 & echo $! > "$pidf" )
    echo "$name sync-worker 已启动"
  done
  sleep 2
  "$0" status || true
  ;;
stop)
  stop_one stock; stop_one precious; stop_one stock-worker; stop_one precious-worker
  ;;
status)
  code=$(curl -s -o /dev/null -w '%{http_code}' "http://127.0.0.1:$STOCK_PORT/api/v1/health" || echo 000)
  echo "stock    :$STOCK_PORT  health=$code"
  code=$(curl -s -o /dev/null -w '%{http_code}' "http://127.0.0.1:$PRECIOUS_PORT/api/v1/health" || echo 000)
  echo "precious :$PRECIOUS_PORT  health=$code（口令见 secrets 的 center.password）"
  ;;
logs)
  tail -n 20 "$STATE_DIR"/*.log 2>/dev/null || echo "还没有日志"
  ;;
*)
  sed -n '2,18p' "$0"; exit 2 ;;
esac