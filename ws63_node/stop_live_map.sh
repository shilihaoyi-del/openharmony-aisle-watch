#!/usr/bin/env bash
# 停止实时 SLAM 地图数据链（filter + mapper + ros_state.py）。按 run_dir 下的 pid 文件精确停止。
set -euo pipefail
run_dir=${1:?supply the acceptance run directory holding filter.pid, mapper.pid and ros_state.pid}

for name in ros_state mapper filter; do
  pid_file="$run_dir/$name.pid"
  if [[ -f "$pid_file" ]]; then
    pid=$(cat "$pid_file")
    if kill -0 "$pid" 2>/dev/null; then
      kill -TERM "$pid" 2>/dev/null || true
      echo "$name stopped (PID $pid)"
    else
      echo "$name already stopped (PID $pid)"
    fi
    rm -f "$pid_file"
  else
    echo "$name pid file not found"
  fi
done
