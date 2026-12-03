#!/bin/sh
# 本机看板：把 stock-dashboard 的板块/任务产出发布成一页，并顺带显示中心接收情况。
#
#   ./scripts/local_dashboard.sh start     起服务（默认 8790，局域网可访问）
#   ./scripts/local_dashboard.sh stop      停
#   ./scripts/local_dashboard.sh status    健康检查
#   ./scripts/local_dashboard.sh render    出一份静态页 dashboard/index.html
#   ./scripts/local_dashboard.sh smoke     自检：中心能不能读、本机能不能写
#
# 环境变量（都有默认值）：
#   ASYNC_DASHBOARD_DIR     框架目录（不设则依次找 ../async-dashboard、../../async-dashboard）
#   ASYNC_DASHBOARD_STATE   快照文件，默认 <root>/dashboard/state.json
#   ASYNC_DASHBOARD_SERVER  本机节点名，默认主机名
#   ASYNC_DASHBOARD_CENTER  中心地址，默认 https://stock-dashboard.coze.site
#   ASYNC_DASHBOARD_PORT    端口，默认 8790
#   ASYNC_DASHBOARD_HOST    监听地址，默认 0.0.0.0
set -e

ROOT=$(cd "$(dirname "$0")/.." && pwd)
CASE_DIR="$ROOT/case"
ADAPTER="$CASE_DIR/_lib/async_dashboard_adapter.py"
STATE=${ASYNC_DASHBOARD_STATE:-$ROOT/dashboard/state.json}
PORT=${ASYNC_DASHBOARD_PORT:-8790}
HOST=${ASYNC_DASHBOARD_HOST:-0.0.0.0}
CENTER=${ASYNC_DASHBOARD_CENTER:-https://stock-dashboard.coze.site}
LOG="$ROOT/dashboard/serve.log"
PIDF="$ROOT/dashboard/serve.pid"

if [ -z "$ASYNC_DASHBOARD_DIR" ]; then
  for c in "$ROOT/../async-dashboard" "$ROOT/../../async-dashboard"; do
    [ -d "$c/async_dashboard" ] && ASYNC_DASHBOARD_DIR=$c && break
  done
fi
export ASYNC_DASHBOARD_DIR ASYNC_DASHBOARD_STATE="$STATE" \
       ASYNC_DASHBOARD_CENTER="$CENTER" \
       ASYNC_DASHBOARD_SERVER="${ASYNC_DASHBOARD_SERVER:-$(hostname)}"

mkdir -p "$ROOT/dashboard"

case "$1" in
start)
  if [ -f "$PIDF" ] && kill -0 "$(cat "$PIDF")" 2>/dev/null; then
    echo "已在运行 pid=$(cat "$PIDF")：http://$HOST:$PORT/"
    exit 0
  fi
  python3 "$ADAPTER" serve --host "$HOST" --port "$PORT" >>"$LOG" 2>&1 &
  echo $! > "$PIDF"
  sleep 2
  echo "已启动 pid=$(cat "$PIDF")：http://$HOST:$PORT/" | tee -a "$LOG"
  ;;
stop)
  if [ -f "$PIDF" ]; then
    kill "$(cat "$PIDF")" 2>/dev/null || true
    rm -f "$PIDF"
    echo "已停止"
  else
    echo "没有在跑"
  fi
  ;;
status)
  python3 - "$PORT" <<'PY'
import json, sys, urllib.request
port = sys.argv[1]
try:
    got = json.load(urllib.request.urlopen("http://127.0.0.1:%s/api/v1/health" % port, timeout=3))
except Exception as e:
    print("未就绪：%s" % e); sys.exit(1)
print(json.dumps(got, ensure_ascii=False, indent=2))
PY
  ;;
render)
  python3 "$ADAPTER" render -o "$ROOT/dashboard/index.html"
  echo "静态页：$ROOT/dashboard/index.html"
  ;;
smoke)
  python3 - "$CENTER" <<'PY'
import json, sys, urllib.request
center = sys.argv[1].rstrip("/")
def get(p):
    try:
        with urllib.request.urlopen(center + p, timeout=5) as r:
            return json.load(r)
    except Exception as e:
        return {"error": str(e)}
print("中心 /v1/stats：", json.dumps(get("/v1/stats"), ensure_ascii=False)[:600])
PY
  python3 - "$ROOT" <<'PY'
import sys
root = sys.argv[1]
sys.path.insert(0, root + "/case/_lib")
import ingest_forward as F
got = F.forward("clearance_cycle", [{"obs_date": "2026-12-03", "metric_key": "smoke.check",
                                     "security_id": "_", "value_num": 1, "quality": "ok"}])
print("本机 → 中心：", got)
PY
  ;;
*)
  sed -n '2,20p' "$0"
  exit 2
  ;;
esac