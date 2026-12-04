#!/usr/bin/env bash
# 一键实测：启动 Flask 服务 → HTTP 端到端测试 → Node 前端接收器测试。
# 用法：PORT=8013 ./tests/run_checks.sh
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PORT="${PORT:-8013}"
BASE_URL="http://127.0.0.1:${PORT}"
mkdir -p "$ROOT/reports"

# 若系统 python 没有 flask，尝试把常见用户级 site-packages 加入 PYTHONPATH
export PYTHONPATH="${PYTHONPATH:-}"
if ! python3 -c "import flask" >/dev/null 2>&1; then
  PY_VER="$(python3 -c 'import sys; print(f"{sys.version_info.major}.{sys.version_info.minor}")')"
  for cand in \
    "/tmp/pyhome/.local/lib/python${PY_VER}/site-packages" \
    "$HOME/.local/lib/python${PY_VER}/site-packages"; do
    if [ -d "$cand" ]; then
      export PYTHONPATH="${cand}${PYTHONPATH:+:${PYTHONPATH}}"
    fi
  done
fi

echo "[run_checks] python: $(python3 -c 'import flask,sys; print(sys.version.split()[0], "Flask", flask.__version__)')"
echo "[run_checks] starting Flask on ${BASE_URL} ..."
PORT="$PORT" python3 "$ROOT/app.py" >"$ROOT/reports/server.log" 2>&1 &
SRV_PID=$!

cleanup() {
  kill "$SRV_PID" >/dev/null 2>&1 || true
  wait "$SRV_PID" >/dev/null 2>&1 || true
}
trap cleanup EXIT

ready=0
for _ in $(seq 1 80); do
  if curl -fsS "${BASE_URL}/api/health" >/dev/null 2>&1; then ready=1; break; fi
  sleep 0.25
done
if [ "$ready" -ne 1 ]; then
  echo "[run_checks] 服务启动失败，最近日志：" >&2
  tail -40 "$ROOT/reports/server.log" >&2 || true
  exit 1
fi
echo "[run_checks] 服务就绪。"

echo "[run_checks] == HTTP 端到端测试（原画面演练 9 用例） =="
BASE_URL="$BASE_URL" python3 "$ROOT/tests/test_drill_http.py"

echo "[run_checks] == 启动演练引擎单测（sim/bootdrill.py 11 用例） =="
PYTHONPATH="$ROOT${PYTHONPATH:+:$PYTHONPATH}" python3 "$ROOT/tests/test_boot_drill.py"

echo "[run_checks] == 启动演练 HTTP 端到端测试（5 用例，含两组规定试跑） =="
BASE_URL="$BASE_URL" python3 "$ROOT/tests/test_boot_drill_http.py"

echo "[run_checks] == 前端 receiver.js Node 测试 =="
node "$ROOT/tests/test_receiver.js"

echo "[run_checks] == 启动演练 bootdrill.js 装配器 Node 测试 =="
node "$ROOT/tests/test_bootdrill.js"

if node -e "require.resolve('jsdom')" >/dev/null 2>&1; then
  echo "[run_checks] == jsdom 真实 DOM 全流程冒烟（含启动演练） =="
  BASE_URL="$BASE_URL" node "$ROOT/tests/dom_smoke.js"
else
  echo "[run_checks] 跳过 jsdom DOM 冒烟（如需：npm install jsdom 后重跑）"
fi

echo "[run_checks] ALL CHECKS PASSED"
