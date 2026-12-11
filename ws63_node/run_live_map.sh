#!/usr/bin/env bash
# 启动实时 SLAM 地图数据链（150° 木板方向建图支路）：
#   scan_sector_filter(/scan -> /scan_slam_front) + hector_mapping(/scan_slam_front -> /map)
#   + ros_state.py(/map + /scan_slam_front -> live.json)
# 只消费现有 /scan，不启动第二个 RPLIDAR 驱动，避免与监测链抢串口。
set -eo pipefail
directory=$(cd -- "$(dirname -- "$0")" && pwd)
run_dir=${1:?supply the acceptance run directory for logs and pid files}

CENTER=${SLAM_FRONT_CENTER:-175}
WIDTH=${SLAM_FRONT_WIDTH:-150}
SCAN_TOPIC=${SLAM_SCAN_TOPIC:-/scan_slam_front}
INPUT_TOPIC=${SLAM_INPUT_TOPIC:-/scan}

source /opt/ros/melodic/setup.bash
source "${SLAM_WORKSPACE_SETUP:-$HOME/slam_ws/devel/setup.bash}"
set -u
export ROS_MASTER_URI="http://127.0.0.1:${ROS_PORT:-11321}"
mkdir -p -- "$run_dir"
run_dir=$(cd -- "$run_dir" && pwd)

if ! timeout 2 rosparam list >/dev/null 2>&1; then
  echo "ROS master not reachable at $ROS_MASTER_URI" >&2
  exit 1
fi

# 1. 扇区过滤节点
if timeout 2 rostopic list 2>/dev/null | grep -qx "$SCAN_TOPIC"; then
  echo "filter already publishing $SCAN_TOPIC"
else
  python "$directory/scan_sector_filter.py" --input "$INPUT_TOPIC" --output "$SCAN_TOPIC" \
    --center "$CENTER" --width "$WIDTH" >"$run_dir/filter.log" 2>&1 &
  echo "$!" >"$run_dir/filter.pid"
  echo "filter started (PID $(cat "$run_dir/filter.pid"), center=$CENTER width=$WIDTH)"
fi

# 2. mapper（订阅过滤话题，不抢串口）
if timeout 2 rostopic list 2>/dev/null | grep -qx /map; then
  echo "mapper already publishing /map"
else
  roslaunch nano_slam mapping.launch start_driver:=false start_mapper:=true \
    scan_topic:="$SCAN_TOPIC" mapping_frame:=laser >"$run_dir/mapper.log" 2>&1 &
  echo "$!" >"$run_dir/mapper.pid"
  echo "mapper started (PID $(cat "$run_dir/mapper.pid"), scan_topic=$SCAN_TOPIC)"
fi

# 3. 地图导出器（叠加层用同一过滤话题）
cd "$directory/dashboard"
python ros_state.py --output live.json --scan-topic "$SCAN_TOPIC" --source live \
  >"$run_dir/ros_state.log" 2>&1 &
echo "$!" >"$run_dir/ros_state.pid"
echo "ros_state started (PID $(cat "$run_dir/ros_state.pid"))"
