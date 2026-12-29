#!/usr/bin/env bash
# ============================================================================
# 一键启停两个本地服务 (ERP 工作台 + 赛狐广告数据平台)
#
#   用法:
#     ./start_services.sh            # 启动统一服务 (已运行则跳过)
#     ./start_services.sh start      # 同上
#     ./start_services.sh stop       # 停止服务
#     ./start_services.sh restart    # 重启服务
#     ./start_services.sh status     # 查看状态
#     ./start_services.sh logs erp   # 跟踪日志 (erp | ads 均为同一份日志)
#
#   服务 (单端口对外):
#     erp  本目录 (browser_toolkit)  python -m server.app  :8000
#          已内置广告分析服务 adsAutoAna (../adsAutoAna), 通过 /adsauto/ 访问;
#          其内部进程仅监听 127.0.0.1:8320, 由 ERP 启动时自动拉起/关闭, 无需单独启动。
#
#   日志: ~/Library/Logs/erp-services/erp.log (含内置广告服务输出)
#   PID : ~/Library/Logs/erp-services/pids/erp.pid
# ============================================================================
set -uo pipefail

# 脚本位于 browser_toolkit/ 下: ERP 就是脚本所在目录, 广告平台是其同级目录
ERP_DIR="$(cd "$(dirname "$0")" && pwd)"
ADS_DIR="$(cd "$(dirname "$0")/../adsAutoAna" 2>/dev/null && pwd || echo "$(dirname "$0")/../adsAutoAna")"
ERP_PORT=8000
ADS_PORT=8320

LOG_DIR="$HOME/Library/Logs/erp-services"
PID_DIR="$LOG_DIR/pids"

GREEN='\033[0;32m'; RED='\033[0;31m'; YELLOW='\033[1;33m'; BLUE='\033[0;34m'; NC='\033[0m'

mkdir -p "$LOG_DIR" "$PID_DIR"

pick_python() {
  local p
  for p in "$ERP_DIR/.venv/bin/python" \
           "/Library/Frameworks/Python.framework/Versions/3.11/bin/python3" \
           "$(command -v python3.11 2>/dev/null)" \
           "$(command -v python3 2>/dev/null)"; do
    [ -n "$p" ] && [ -x "$p" ] && { echo "$p"; return 0; }
  done
  echo "python3"
}

PYTHON="$(pick_python)"

port_pid() { lsof -nP -iTCP:"$1" -sTCP:LISTEN -t 2>/dev/null | head -1; }
port_busy() { [ -n "$(port_pid "$1")" ]; }

http_code() { curl -s -o /dev/null -w "%{http_code}" --max-time 2 "http://127.0.0.1:$1" 2>/dev/null; }

wait_ready() {   # wait_ready <port> <秒数>
  local port="$1" max="${2:-40}" i code
  for ((i = 1; i <= max; i++)); do
    code="$(http_code "$port")"
    [ -n "$code" ] && [ "$code" != "000" ] && { echo "$code"; return 0; }
    sleep 1
  done
  echo "000"; return 1
}

# start_one <name> <dir> <port> <cmd...>
start_one() {
  local name="$1" dir="$2" port="$3"; shift 3
  local log="$LOG_DIR/$name.log" pidf="$PID_DIR/$name.pid"

  if port_busy "$port"; then
    printf "${GREEN}✅ %-3s 已在运行${NC} 端口 %s  PID %s\n" "$name" "$port" "$(port_pid "$port")"
    return 0
  fi
  if [ ! -d "$dir" ]; then
    printf "${RED}❌ %-3s 目录不存在: %s${NC}\n" "$name" "$dir"
    return 1
  fi

  printf "${BLUE}🚀 %-3s 启动中${NC}  %s  (端口 %s)\n" "$name" "$dir" "$port"
  echo "----- $(date '+%Y-%m-%d %H:%M:%S') start -----" >>"$log"
  (
    cd "$dir" || exit 1
    unset PYTHONPATH
    export LANG="${LANG:-zh_CN.UTF-8}" LC_ALL="${LC_ALL:-zh_CN.UTF-8}"
    nohup "$@" >>"$log" 2>&1 </dev/null &
    echo $! >"$pidf"
  )

  local code
  code="$(wait_ready "$port" 40)"
  if [ "$code" != "000" ]; then
    printf "${GREEN}✅ %-3s 已就绪${NC}  http://127.0.0.1:%s  (HTTP %s)  PID %s\n" \
      "$name" "$port" "$code" "$(cat "$pidf" 2>/dev/null || echo '?')"
  else
    printf "${RED}❌ %-3s 启动失败${NC} 查看日志: %s\n" "$name" "$log"
    tail -n 12 "$log" | sed 's/^/     /'
    return 1
  fi
}

stop_one() {
  local name="$1" port="$2"
  local pidf="$PID_DIR/$name.pid"
  local pid
  pid="$(port_pid "$port")"
  [ -z "$pid" ] && pid="$(cat "$pidf" 2>/dev/null || true)"

  if [ -z "$pid" ] || ! kill -0 "$pid" 2>/dev/null; then
    printf "${YELLOW}⚪ %-3s 未运行${NC}\n" "$name"
    rm -f "$pidf"
    return 0
  fi

  printf "${BLUE}🛑 %-3s 停止中${NC}  PID %s\n" "$name" "$pid"
  kill "$pid" 2>/dev/null
  for _ in $(seq 1 15); do
    kill -0 "$pid" 2>/dev/null || break
    sleep 1
  done
  if kill -0 "$pid" 2>/dev/null; then
    kill -9 "$pid" 2>/dev/null
    sleep 1
  fi
  rm -f "$pidf"
  printf "${GREEN}✅ %-3s 已停止${NC}\n" "$name"
}

status_one() {
  local name="$1" port="$2" url="$3"
  local pid code
  pid="$(port_pid "$port")"
  if [ -n "$pid" ]; then
    code="$(http_code "$port")"
    printf "${GREEN}● %-3s 运行中${NC}  端口 %-5s PID %-7s HTTP %-3s %s\n" "$name" "$port" "$pid" "$code" "$url"
  else
    printf "${RED}○ %-3s 已停止${NC}  端口 %s\n" "$name" "$port"
  fi
}

start_all() {
  # 广告分析服务 (adsAutoAna) 由 ERP 启动时内置拉起并同端口代理, 不再单独启动
  start_one erp "$ERP_DIR" "$ERP_PORT" "$PYTHON" -m server.app
}

stop_all() {
  # 先停 ERP (触发其关闭内置广告子进程), 再清理可能残留的 8320
  stop_one erp "$ERP_PORT"
  stop_one ads "$ADS_PORT"
}

status_all() {
  echo "──────────────────────────────────────────────────────────────────────"
  echo " Python: $PYTHON"
  echo " 日志目录: $LOG_DIR"
  echo "──────────────────────────────────────────────────────────────────────"
  status_one erp "$ERP_PORT" "http://127.0.0.1:$ERP_PORT  (广告平台: /adsauto/)"
  status_one "ads(内置)" "$ADS_PORT" "http://127.0.0.1:$ADS_PORT (内部端口)"
  echo "──────────────────────────────────────────────────────────────────────"
}

case "${1:-start}" in
  start)   start_all ;;
  stop)    stop_all ;;
  restart) stop_all; echo; start_all ;;
  status)  status_all ;;
  logs)
    case "${2:-erp}" in
      erp|ads) tail -f "$LOG_DIR/erp.log" ;;
      *)   echo "用法: $0 logs [erp|ads]" ;;
    esac ;;
  *)
    echo "用法: $0 {start|stop|restart|status|logs [erp|ads]}"
    exit 1 ;;
esac
