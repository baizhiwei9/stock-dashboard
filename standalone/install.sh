#!/usr/bin/env bash
# ============================================================
# standalone 一键部署（2026-12-02）
#
#   bash standalone/install.sh                  # 装环境 + 装成员库 + 写配置 + 装 crontab + 自检
#   bash standalone/install.sh --dry-run        # 只打印将要做的事
#   bash standalone/install.sh --no-cron        # 不碰 crontab
#   bash standalone/install.sh --refresh        # 强制重新 clone/pull 成员库
#   AS_ROOT=/opt/AnchorStructor bash standalone/install.sh
#
# 布局（AnchorStructor 大一统环境，**所有成员是同一层的兄弟目录**）：
#
#   AnchorStructor/                 ← 清单仓库（bootstrap.sh / members.toml）
#   ├── techAnly-summary/           ← git clone，不用 tarball
#   ├── commodities_strategies/
#   ├── stock-dashboard/            ← 本仓库（standalone 在它里面）
#   ├── datahub-multi-tier/
#   └── .venv/                      ← 一个解释器，所有成员 pip install -e
#
# 装完以后：跨库一律 `import`，脚本里没有 sys.path、也没有绝对路径。
# 「薄壳转发」和「散落在各处的源码路径」都不再需要。
#
# 原则：crontab 只增不覆盖（只管理 MARK 标记块）；幂等，重复执行结果一致。
# ============================================================
set -uo pipefail

MARK_BEGIN="# >>> standalone tasks (managed by install.sh) >>>"
MARK_END="# <<< standalone tasks <<<"

OWNER="${ANCHORSTRUCTOR_OWNER:-baizhiwei9}"
# 公开成员（meta 仓库 bootstrap.sh 里那三个 + 本仓库）
PUBLIC_REPOS=(techAnly-summary commodities_strategies stock-dashboard)
# 私有成员（需要 GH_TOKEN）
PRIVATE_REPOS=(datahub-multi-tier)

DRY=0; NO_CRON=0; REFRESH=0
while [ $# -gt 0 ]; do
  case "$1" in
    --dry-run) DRY=1 ;;
    --no-cron) NO_CRON=1 ;;
    --refresh) REFRESH=1 ;;
    -h|--help) sed -n '2,26p' "$0"; exit 0 ;;
    *) echo "未知参数: $1"; exit 2 ;;
  esac
  shift
done

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
STOCK_ROOT="$(cd "$HERE/.." && pwd)"

say() { printf '%s\n' "$*"; }
run() { if [ "$DRY" = 1 ]; then say "  [dry] $*"; else "$@"; fi; }

# ── 0. 配置（先读，后面要用 token / 根目录 / 数据目录）────────────
CONF="$HERE/config.env"
if [ -f "$CONF" ]; then
  # 显式传入的环境变量优先于 config.env：config 只提供默认值。
  # 先快照当前导出变量，source 完再恢复，避免 config 里的旧值覆盖
  # `AS_ROOT=... bash install.sh` 这类显式调用（2026-12-02）。
  _ENV_SNAPSHOT="$(export -p)"
  set -a; . "$CONF"; set +a
  eval "$_ENV_SNAPSHOT"
  unset _ENV_SNAPSHOT
fi
TOKEN="${GH_TOKEN:-${GITHUB_TOKEN:-}}"
WS="${WORKSPACE:-${OPENCLAW_WORKSPACE:-$HOME/.openclaw/workspace}}"

# AnchorStructor 根：优先 env → config.env → 本仓库的上一层（正常就是它）
AS_ROOT="${AS_ROOT:-${ANCHORSTRUCTOR_ROOT:-}}"
if [ -z "$AS_ROOT" ]; then
  if [ -d "$(dirname "$STOCK_ROOT")/techAnly-summary" ] || \
     [ -d "$(dirname "$STOCK_ROOT")/AnchorStructor" ]; then
    AS_ROOT="$(dirname "$STOCK_ROOT")"
  else
    AS_ROOT="$HOME/AnchorStructor"
  fi
fi

# crontab.jobs 的日志全部落到 $WS/.cache，这里先建好，否则首轮任务直接失败
run mkdir -p "$WS/.cache"

say "== standalone 部署 =="
say "  AnchorStructor 根 : $AS_ROOT"
say "  本仓库            : $STOCK_ROOT"
say "  数据目录          : $WS"
say "  模式              : $([ "$DRY" = 1 ] && echo dry-run || echo 实际执行)"

# 本仓库如果不在 AS_ROOT 下，明确提示（不强搬，避免弄乱现有部署）
if [ "$STOCK_ROOT" != "$AS_ROOT/stock-dashboard" ]; then
  say "  ⚠️ 本仓库不在 $AS_ROOT/stock-dashboard"
  say "     成员库会装到 $AS_ROOT 下；本仓库原地保留（standalone 照样能跑，"
  say "     因为跨库靠 import 不靠目录）。想统一：git clone 到 $AS_ROOT/stock-dashboard 再跑本脚本。"
fi

# ── 1. Python ────────────────────────────────────────────────
PY="${PYTHON:-python3}"
command -v "$PY" >/dev/null 2>&1 || { echo "❌ 找不到 python3（需要 >= 3.10）"; exit 1; }
say "  Python: $("$PY" -V 2>&1)"
"$PY" -c 'import sys; sys.exit(0 if sys.version_info[:2] >= (3,10) else 1)' \
  || { echo "❌ 需要 Python >= 3.10"; exit 1; }

# ── 2. clone 成员（同一层兄弟目录）───────────────────────────
clone_member() {
  local repo="$1" needed_token="$2"
  local dir="$AS_ROOT/$repo"
  if [ -d "$dir/.git" ]; then
    if [ "$REFRESH" = 1 ]; then
      say "  → 更新 $repo"
      run git -C "$dir" pull --ff-only || say "    ⚠️ $repo 更新失败（网络/分叉），继续用现有代码"
    else
      say "  $repo 已存在（--refresh 可更新）"
    fi
    return 0
  fi
  [ -d "$dir" ] && { say "  $repo 目录已存在但没有 .git（视为源码副本，跳过 clone）"; return 0; }
  if [ "$needed_token" = 1 ] && [ -z "$TOKEN" ]; then
    say "  ⚠️ 跳过 $repo（私有库，需要 GH_TOKEN）"
    return 0
  fi
  say "  → clone $repo"
  if [ "$DRY" = 1 ]; then say "  [dry] clone $OWNER/$repo → $dir"; return 0; fi
  mkdir -p "$AS_ROOT"
  local url
  if [ -n "$TOKEN" ]; then
    url="https://x-access-token:${TOKEN}@github.com/$OWNER/$repo.git"
  else
    url="https://github.com/$OWNER/$repo.git"
  fi
  git clone --depth 1 "$url" "$dir" 2>/dev/null \
    || git clone --depth 1 "https://github.com/$OWNER/$repo.git" "$dir" \
    || { rm -rf "$dir"; say "    ❌ $repo clone 失败"; return 1; }
  # 带 token 的 clone URL 会留在 .git/config 里，立刻改回干净地址（2026-12-02）
  if [ -n "$TOKEN" ] && [ -d "$dir/.git" ]; then
    git -C "$dir" remote set-url origin "https://github.com/$OWNER/$repo.git" 2>/dev/null || true
  fi
  say "    ✅ $repo"
}

say "  → 准备成员库"
for r in "${PUBLIC_REPOS[@]}"; do
  # 本仓库就是 stock-dashboard：已在原地，不重复 clone
  if [ "$r" = "stock-dashboard" ] && [ "$STOCK_ROOT" != "$AS_ROOT/stock-dashboard" ]; then
    say "  stock-dashboard 使用当前目录：$STOCK_ROOT"
    continue
  fi
  clone_member "$r" 0
done
for r in "${PRIVATE_REPOS[@]}"; do clone_member "$r" 1; done

# ── 3. 虚拟环境（AnchorStructor 根下一个 .venv，所有成员共用）──
VENV="${VENV:-${STANDALONE_VENV:-$AS_ROOT/.venv}}"
say "  虚拟环境: $VENV"
if [ ! -x "$VENV/bin/python" ]; then
  say "  → 创建虚拟环境"
  run "$PY" -m venv "$VENV" || { echo "❌ venv 创建失败（Debian 需 apt install python3-venv）"; exit 1; }
fi
VPY="$VENV/bin/python"; VPIP="$VENV/bin/pip"
run "$VPIP" install -q --upgrade pip

# ── 4. 全局运行时依赖 + 成员库（pip install -e）───────────────
RUNTIME_REQ="$AS_ROOT/requirements-runtime.txt"
if [ -f "$RUNTIME_REQ" ]; then
  say "  → 安装全局运行时依赖（requirements-runtime.txt）"
  run "$VPIP" install -q -r "$RUNTIME_REQ" || say "  ⚠️ 运行时依赖安装有失败项"
else
  say "  → 未找到 requirements-runtime.txt，按内置清单安装"
  run "$VPIP" install -q numpy pandas scipy requests matplotlib mplfinance \
      akshare tushare pyarrow Pillow \
    || { echo "❌ 依赖安装失败"; exit 1; }
fi

say "  → 以可编辑模式安装成员库"
INSTALLED=0
for r in "${PUBLIC_REPOS[@]}" "${PRIVATE_REPOS[@]}"; do
  d="$AS_ROOT/$r"
  [ "$r" = "stock-dashboard" ] && d="$STOCK_ROOT"
  if [ ! -d "$d" ]; then say "    -- 跳过 $r（目录不存在）"; continue; fi
  if [ ! -f "$d/pyproject.toml" ] && [ ! -f "$d/setup.py" ]; then
    say "    -- 跳过 $r（无 pyproject/setup.py，非可安装库）"; continue
  fi
  if [ "$DRY" = 1 ]; then say "  [dry] pip install -e $d"; INSTALLED=$((INSTALLED+1)); continue; fi
  if "$VPIP" install -q -e "$d"; then
    say "    ✅ $r"; INSTALLED=$((INSTALLED+1))
  else
    say "    ❌ $r 安装失败"
  fi
done
[ "$INSTALLED" -gt 0 ] || { echo "❌ 一个成员都没装上，中止"; exit 1; }

# ── 5. 配置 ──────────────────────────────────────────────────
if [ ! -f "$CONF" ]; then
  say "  → 生成 config.env"
  if [ "$DRY" = 1 ]; then
    say "  [dry] cp config.env.example config.env (+ 写入 WORKSPACE)"
  else
    cp "$HERE/config.env.example" "$CONF"
    { echo ""; echo "# ===== install.sh 自动写入（$(date +%F)）====="
      echo "WORKSPACE=$WS"; echo "AS_ROOT=$AS_ROOT"; } >> "$CONF"
    say "     ⚠️ 请编辑 $CONF 填 FEISHU_WEBHOOK"
  fi
else
  say "  config.env 已存在（保持不变）"
fi

# ── 6. 自检（从 /tmp 跑，证明不依赖当前目录）─────────────────
say "  → 自检"
if [ "$DRY" = 1 ]; then
  say "  [dry] $VPY $HERE/cron_guard/guard.py --dry"
  say "  [dry] $VPY $HERE/market_tech/run.py --help"
else
  ( cd /tmp && OPENCLAW_WORKSPACE="$WS" AS_ROOT="$AS_ROOT" \
      "$VPY" "$HERE/cron_guard/guard.py" --dry 2>&1 | tail -16 )
  ( cd /tmp && AS_ROOT="$AS_ROOT" "$VPY" - <<EOF
import sys
sys.path.insert(0, "$HERE")
import _shared as S
try:
    print("    大盘技术拆解入口:", " ".join(S.tech_entry([])))
except SystemExit as e:
    print("   ", e); sys.exit(1)
EOF
  )
fi

# ── 7. crontab（只增不覆盖）───────────────────────────────────
JOBS_FILE="$HERE/crontab.jobs"
if [ "$NO_CRON" = 1 ]; then
  say "  --no-cron：跳过 crontab"
elif [ ! -f "$JOBS_FILE" ]; then
  say "  ⚠️ 缺少 $JOBS_FILE，跳过 crontab"
else
  say "  → 安装 crontab 标记块"
  CUR="$(crontab -l 2>/dev/null || true)"
  # ── 7a. 已被别处托管的任务不再重复写（issue #259）─────────────────
  # 本机已把 market_tech / cron_guard / liquidity_monitor 收进了 precious-task 的 wrapper
  # （standalone/jobs/DH4300PLUS/*.sh），或者 crontab 里已经有同命令的裸行；
  # 再写一遍就是同点跑两遍：出两张图 / 重复告警 / 重复推送。
  PT_ROOT="${PRECIOUS_ROOT:-/root/ghwork/precious-task}"
  JOBS_DIR="$PT_ROOT/standalone/jobs/DH4300PLUS"
  JOBS_FILTERED=""; SKIPPED_JOBS=""
  while IFS= read -r _line; do
    _wrapper=""; _key=""
    case "$_line" in
      *standalone/market_tech/run.py*)       _wrapper="market-tech-daily.sh"; _key="standalone/market_tech/run.py" ;;
      *standalone/cron_guard/guard.py*)      _wrapper="";                       _key="cron_guard/guard.py" ;;
      *standalone/liquidity_monitor/run.py*) _wrapper="liquidity-monitor.sh";   _key="standalone/liquidity_monitor/run.py" ;;
    esac
    if [ -n "$_key" ]; then
      if { [ -n "$_wrapper" ] && [ -x "$JOBS_DIR/$_wrapper" ]; } \
         || printf '%s\n' "$CUR" | grep -qF "$_key"; then
        SKIPPED_JOBS="$SKIPPED_JOBS ${_wrapper:-$_key}"
        continue
      fi
    fi
    JOBS_FILTERED="$JOBS_FILTERED$_line
"
  done < "$JOBS_FILE"
  [ -n "$SKIPPED_JOBS" ] && say "    跳过已托管任务（不再重复写）：$SKIPPED_JOBS"
  BLOCK="$MARK_BEGIN
$(printf '%s' "$JOBS_FILTERED" | sed -e "s|__VENV__|$VENV|g" -e "s|__ROOT__|$STOCK_ROOT|g" -e "s|__WS__|$WS|g")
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
