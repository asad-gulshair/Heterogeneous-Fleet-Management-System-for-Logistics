#!/usr/bin/env bash
# Starts Gazebo + Nav2 + TurtleBot3 on the CURRENT TusCore layout, then the bridge that lets TusCore drive it.
#   TUSCORE_URL  where TusCore runs            (default http://tuscore:8000)
#   TUSCORE_KEY  WMS API key (API page, admin) (not needed when TusCore runs with TUSCORE_AUTH=off)
#   ROBOT        twin robot to drive           (default tote_amr_1)
#   HEADLESS     False = show the Gazebo window (needs X11 / WSLg)
#   FAKE         1 = no Gazebo/Nav2, use fake_nav2.py (quick check of the link)
set -euo pipefail
[ -f /opt/ros/humble/setup.bash ] && source /opt/ros/humble/setup.bash   # (not needed when ROS is already sourced)
URL="${TUSCORE_URL:-http://tuscore:8000}"; KEY="${TUSCORE_KEY:-}"; ROBOT="${ROBOT:-tote_amr_1}"
H=(-fsS -H "X-API-Key: ${KEY}")
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"            # tuscore_bridge.py and fake_nav2.py live here
DATA="${DATA:-/data}"; mkdir -p "${DATA}" 2>/dev/null || DATA="${TMPDIR:-/tmp}/tuscore_ros2"
mkdir -p "${DATA}" && cd "${DATA}"

echo "[tuscore-ros2] waiting for TusCore at ${URL} ..."
until curl "${H[@]}" -o /dev/null "${URL}/api/ros2/spawn/${ROBOT}"; do sleep 2; done

echo "[tuscore-ros2] downloading world, map and spawn pose of ${ROBOT}"
curl "${H[@]}" "${URL}/api/ros2/world.sdf" -o tuscore.world
curl "${H[@]}" "${URL}/api/ros2/map.pgm"   -o map.pgm
curl "${H[@]}" "${URL}/api/ros2/map.yaml"  -o map.yaml
SPAWN=$(curl "${H[@]}" "${URL}/api/ros2/spawn/${ROBOT}")
X=$(python3 -c "import json,sys; print(json.loads(sys.argv[1])['x'])" "$SPAWN")
Y=$(python3 -c "import json,sys; print(json.loads(sys.argv[1])['y'])" "$SPAWN")
echo "[tuscore-ros2] ${ROBOT} starts at x=${X} y=${Y} (map frame)"

SIM_TIME=true
if [ "${FAKE:-0}" = "1" ]; then
  SIM_TIME=false
  python3 "${HERE}/fake_nav2.py" --ros-args -p speed:=1.0 &
else
  ros2 launch nav2_bringup tb3_simulation_launch.py \
      world:="${DATA}/tuscore.world" map:="${DATA}/map.yaml" \
      x_pose:="${X}" y_pose:="${Y}" z_pose:=0.01 \
      headless:="${HEADLESS:-True}" use_rviz:=False &
  echo "[tuscore-ros2] waiting for Nav2 ..."
  until ros2 action list 2>/dev/null | grep -q navigate_through_poses; do sleep 2; done
  sleep 5
fi

echo "[tuscore-ros2] starting tuscore_bridge"
exec python3 "${HERE}/tuscore_bridge.py" --ros-args \
    -p tuscore_url:="${URL}" -p api_key:="'${KEY}'" -p robot:="${ROBOT}" -p use_sim_time:=${SIM_TIME}
