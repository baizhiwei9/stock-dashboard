#!/usr/bin/env bash
# standalone 一键部署（2026-12-02）
#
#   bash standalone/install.sh              # 装环境 + 拉源码 + 写配置 + 装 crontab + 自检
#   bash standalone/install.sh --dry-run    # 只打印将要做的事
#   bash standalone/install.sh --no-cron    # 不碰 crontab
#   bash standalone/install.sh --refresh    # 重新拉最新源码
#   bash standalone/install.sh --venv /opt/sa-venv
#
# 设计要点（2026-12-02 大佬要求「哪都能执行」）：
#   · **不打 wheel**：源码用 GitHub tarball 拉到 ~/.standalone/，几秒完成，
#     也不需要私有库的 git 权限（api.github.com + token 即可）；
#   · 路径全部写进 config.env（TECH_WS / DATAHUB_WS），脚本里不写死；
#   · crontab **只增不覆盖**：只管理 MARK 标记块，其它行一条不动；
#   · 幂等：重复执行结果一致。
set -uo pipefail

MARK_BEGIN="# >>> standalone tasks (managed by install.sh) >>>"
MARK_END="# <<< standalone tasks <<<"
TECH_REPO="baizhiwei9/techAnly-summary"
DATAHUB_REPO="baizhiwei9/datahub-multi-tier"

DRY=0; NO_CRON=0; VENV=""; REFRESH=0
while [ $# -gt 0 ]; do
  case "$1" in
    --dry-run) DRY=1 ;;
    --no-cron) NO_CRON=1 ;;
    --refresh) REFRESH=1 ;;
    --venv) shift; VENV="${1:-}" ;;
    -h|--help) sed -n '2,18p' "$0"; exit 0 ;;
    *) echo "未知参数: $1"; exit 2 ;;
  esac
  shift
done

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
STOCK_ROOT="$(cd "$HERE/.." && pwd)"
say() { printf '%s\n' "$*"; }
run() { if [ "$DRY" = 1 ]; then say "  [dry] $*"; else "$@"; fi; }

say "== standalone 部署 =="
say "  仓库 : $STOCK_ROOT"
say "  模式 : $([ "$DRY" = 1 ] && echo dry-run || echo 实际执行)"

# ── 1. Python ────────────────────────────────────────────────
PY="${PYTHON:-python3}"
command -v "$PY" >/dev/null 2>&1 || { echo "❌ 找不到 python3（需要 >= 3.10）"; exit 1; }
say "  Python: $("$PY" -V 2>&1)"
"$PY" -c 'import sys; sys.exit(0 if sys.version_info[:2] >= (3,10) else 1)' \
  || { echo "❌ 需要 Python >= 3.10"; exit 1; }

# ── 2. 配置（先读，后面要用 token / 路径）────────────────────
CONF="$HERE/config.env"
if [ -f "$CONF" ]; then
  set -a; . "$CONF"; set +a
fi
TOKEN="${GH_TOKEN:-${GITHUB_TOKEN:-}}"
WS="${WORKSPACE:-${OPENCLAW_WORKSPACE:-$HOME/.openclaw/workspace}}"
SRC_HOME="${STANDALONE_SRC:-$HOME/.standalone}"
say "  数据目录: $WS"
say "  源码目录: $SRC_HOME"

# ── 3. 虚拟环境 ──────────────────────────────────────────────
VENV="${VENV:-${STANDALONE_VENV:-$HOME/.standalone-venv}}"
say "  虚拟环境: $VENV"
if [ ! -x "$VENV/bin/python" ]; then
  say "  → 创建虚拟环境"
  run "$PY" -m venv "$VENV" || { echo "❌ venv 创建失败（Debian 需 apt install python3-venv）"; exit 1; }
fi
VPY="$VENV/bin/python"; VPIP="$VENV/bin/pip"

# ── 4. 运行依赖（纯 pip，公开包）──────────────────────────────
say "  → 安装运行依赖（pandas/numpy/matplotlib/akshare/tushare/mplfinance/Pillow）"
run "$VPIP" install -q --upgrade pip
run "$VPIP" install -q pandas numpy matplotlib mplfinance requests akshare tushare Pillow \
  || { echo "❌ 依赖安装失败（检查网络/pip 源）"; exit 1; }

# ── 5. 拉源码（tarball，不走 git:443）─────────────────────────
fetch_src() {   # $1=repo  $2=目标目录  $3=是否需要 token
  local repo="$1" dest="$2" need_tok="$3"
  local tf="$SRC_HOME/$repo.tar.gz"
  [ "$DRY" = 1 ] && { say "  [dry] 拉取 $repo → $dest"; return 0; }
  mkdir -p "$SRC_HOME"
  local url="https://api.github.com/repos/$repo/tarball/main"
  local hdr=(-H "Accept: application/vnd.github+json" -H "User-Agent: standalone-deploy")
  [ -n "$TOKEN" ] && hdr+=(-H "Authorization: Bearer $TOKEN")
  if ! curl -fsSL --max-time 300 "${hdr[@]}" -o "$tf" "$url"; then
    say "  ❌ 下载失败：$repo（$([ -n "$TOKEN" ] || echo '可能需要 GH_TOKEN')）"
    return 1
  fi
  rm -rf "$dest"; mkdir -p "$dest"
  tar -xzf "$tf" -C "$dest" --strip-components=1 && say "  ✅ $repo → $dest"
}

TECH_DIR="${TECH_WS:-$SRC_HOME/techAnly-summary}"
if [ "$REFRESH" = 1 ] || [ ! -f "$TECH_DIR/strategies/market_tech_daily.py" ]; then
  say "  → 拉取技术分析库（公开）"
  fetch_src "$TECH_REPO" "$TECH_DIR" 0 || { echo "❌ 技术分析库拉取失败"; exit 1; }
else
  say "  技术分析库已存在（--refresh 可更新）: $TECH_DIR"
fi

DATAHUB_DIR="${DATAHUB_WS:-$SRC_HOME/datahub-multi-tier}"
if [ "$REFRESH" = 1 ] || [ ! -d "$DATAHUB_DIR/data_hub" ]; then
  if [ -n "$TOKEN" ]; then
    say "  → 拉取 DataHub（私有，用 token）"
    fetch_src "$DATAHUB_REPO" "$DATAHUB_DIR" 1 \
      || say "  ⚠️ DataHub 拉取失败 → 需要落库的任务会用不到它"
  else
    say "  ⚠️ 未提供 GH_TOKEN，跳过 DataHub（私有库）。需要时在 config.env 里填 GH_TOKEN 重跑"
  fi
else
  say "  DataHub 已存在: $DATAHUB_DIR"
fi

# ── 6. 写配置 ────────────────────────────────────────────────
if [ ! -f "$CONF" ]; then
  say "  → 生成 config.env"
  if [ "$DRY" = 1 ]; then
    say "  [dry] cp config.env.example config.env (+填 TECH_WS/DATAHUB_WS/WORKSPACE)"
  else
    cp "$HERE/config.env.example" "$CONF"
    {
      echo ""
      echo "# ===== install.sh 自动写入（$(date +%F)）====="
      echo "WORKSPACE=$WS"
      echo "TECH_WS=$TECH_DIR"
      [ -d "$DATAHUB_DIR/data_hub" ] && echo "DATAHUB_WS=$DATAHUB_DIR"
    } >> "$CONF"
    say "     ⚠️ 请编辑 $CONF 填 FEISHU_WEBHOOK"
  fi
else
  say "  config.env 已存在（保持不变）。若路径有变，请手动改 TECH_WS / DATAHUB_WS"
fi

# ── 7. 自检 ──────────────────────────────────────────────────
say "  → 自检"
if [ "$DRY" = 1 ]; then
  say "  [dry] $VPY $HERE/cron_guard/guard.py --dry"
  say "  [dry] $VPY $HERE/market_tech/run.py --help"
else
  OPENCLAW_WORKSPACE="$WS" TECH_WS="$TECH_DIR" DATAHUB_WS="$DATAHUB_DIR" \
    "$VPY" "$HERE/cron_guard/guard.py" --dry 2>&1 | tail -16
  TECH_WS="$TECH_DIR" "$VPY" - <<EOF
import os, sys
sys.path.insert(0, "$HERE")
import _shared as S
try:
    print("    大盘技术拆解入口:", " ".join(S.tech_entry([])))
except SystemExit as e:
    print("   ", e); sys.exit(1)
EOF
fi

# ── 8. crontab（只增不覆盖）───────────────────────────────────
JOBS_FILE="$HERE/crontab.jobs"
if [ "$NO_CRON" = 1 ]; then
  say "  --no-cron：跳过 crontab"
elif [ ! -f "$JOBS_FILE" ]; then
  say "  ⚠️ 缺少 $JOBS_FILE，跳过 crontab"
else
  say "  → 安装 crontab 标记块"
  CUR="$(crontab -l 2>/dev/null || true)"
  BLOCK="$MARK_BEGIN
$(sed -e "s|__VENV__|$VENV|g" -e "s|__ROOT__|$STOCK_ROOT|g" -e "s|__WS__|$WS|g" "$JOBS_FILE")
$MARK_END"
  if printf '%s\n' "$CUR" | grep -qF "$MARK_BEGIN"; then
    say "    已存在标记块 → 只替换块内内容（块外原样）"
    NEW="$(printf '%s\n' "$CUR" | awk -v b="$MARK_BEGIN" -v e="$MARK_END" '
      $0==b {skip=1; next} $0==e {skip=0; next} skip!=1 {print}')"
  else
    say "    未发现标记块 → 追加到末尾（原有条目全部保留）"
    NEW="$CUR"
  fi
  NEW="$(printf '%s\n' "$NEW" | sed '/^$/N;/^\n$/D')
$BLOCK"
  if [ "$DRY" = 1 ]; then
    say "  [dry] 将写入 crontab："
    printf '%s\n' "$BLOCK" | sed 's/^/      /'
  else
    printf '%s\n' "$NEW" | crontab -
    say "    ✅ 已写入（当前条目数：$(crontab -l | grep -c .)）"
  fi
fi

say ""
say "完成。常用命令："
say "  看门狗自检 : $VPY $HERE/cron_guard/guard.py --dry"
say "  手动跑日报 : $VPY $HERE/market_tech/run.py --no-push --no-chart"
say "  任务清单   : $VPY $HERE/cron_guard/guard.py --list"
say "  迁机器文档 : $HERE/DEPLOY.md"
