# Driving a ROS 2 robot in Gazebo through Nav2

TusCore can hand one of its robots to a real ROS 2 robot: a TurtleBot3 in Gazebo, or any robot that runs Nav2.
From then on:
- the allocator, traffic rules and missions stay in TusCore;
- the robot's routes go to Nav2 as `NavigateThroughPoses` goals;
- the twin robot waits for the real robot at the end of every leg.

```
TusCore (Windows / Docker)                       ROS 2 Humble (Docker / Linux / WSL2)
  allocator → planner → path of 1 m cells
  Ros2Nav2Adapter: corners → poses (map frame) ──► tuscore_bridge (rclpy) ──► Nav2 navigate_through_poses ──► Gazebo TurtleBot3
  twin waits for SUCCEEDED ◄── POST /api/ros2/bridge every 0.25 s: real pose (TF map→base_footprint) + goal status
```

## Run it with Docker (Gazebo + Nav2 + TurtleBot3)

The ROS 2 image is about 4 GB, and the first build takes 10–20 minutes.

```bash
docker compose --profile ros2 up --build
```

What happens:
1. TusCore starts as usual on http://localhost:8000.
2. The `ros2` container waits for TusCore, then downloads three things for the layout that is running:
   * the Gazebo world: `GET /api/ros2/world.sdf` (walls and racks as boxes);
   * the Nav2 map: `GET /api/ros2/map.pgm` and `map.yaml`. Walls, racks and no-go zones are occupied, at 5 cm per pixel;
   * the start pose of the twin robot: `GET /api/ros2/spawn/tote_amr_1`.
3. It launches Gazebo with Nav2 and a TurtleBot3 Waffle at that pose (`nav2_bringup tb3_simulation_launch.py`,
   headless).
4. It starts `tuscore_bridge`. On its first report, TusCore links `tote_amr_1` to ROS 2. You'll see:
   * the robot card shows *Interface: ROS 2 / Nav2*, the bridge status, the Nav2 goal and the real pose;
   * the 2D plan and 3D view show the real robot as a violet ring next to its twin;
   * the event log says "now driven through ROS 2 / Nav2";
   * the Protocol tab shows every `send_goal /tote_amr_1/navigate_through_poses` message.

**Options** (environment variables or a `.env` file next to `docker-compose.yml`):

| Variable | Default | Meaning |
|---|---|---|
| `ROBOT` | `tote_amr_1` | Which twin robot to drive. Any ground robot works; the drone does not. |
| `TUSCORE_KEY` | empty | The WMS API key from the API page. Needed when login is on, which is the default. |
| `HEADLESS` | `True` | Set `False` to see the Gazebo window. This needs X11 on Linux, or WSLg on Windows 11. |
| `FAKE` | `0` | Set `1` to skip Gazebo and Nav2 and run `fake_nav2.py`, a stand-in. It checks the link in seconds. |

**Before you start:** load the layout you want first (Layout → Run shift). The world is built from the layout that is
running when the container starts. If you change the layout, restart the `ros2` container.

## Run it without Docker (a Linux PC with ROS 2 Humble)

```bash
sudo apt install ros-humble-navigation2 ros-humble-nav2-bringup ros-humble-turtlebot3-gazebo
export TURTLEBOT3_MODEL=waffle GAZEBO_MODEL_PATH=/opt/ros/humble/share/turtlebot3_gazebo/models
TUSCORE_URL=http://<tuscore-pc>:8000 TUSCORE_KEY=<key> ROBOT=tote_amr_1 bash ros2/start.sh
```

`start.sh` finds the bridge next to itself and writes the world and map to `/data`, or to `/tmp/tuscore_ros2` if it
cannot create `/data`. Set `DATA=<folder>` to choose another place.

**A quick check with only rclpy:**

```bash
python3 ros2/fake_nav2.py &
python3 ros2/tuscore_bridge.py --ros-args -p tuscore_url:=http://localhost:8000 -p api_key:=<key> -p robot:=tote_amr_2
```

## A real robot

Any robot with Nav2 works the same way:
1. Localise it in a map that matches the TusCore layout. The easiest way is to use `GET /api/ros2/map.pgm` as its
   map, or to align your SLAM map to the TusCore frame: origin at the bottom-left corner of the floor, x to the
   right, y up, 1 cell = 1 m.
2. Run `tuscore_bridge.py` in the robot's namespace.

**The robot's own safety stays in charge.** Nav2's costmaps avoid people and pallets that are not in the TusCore
map, and the robot's safety scanners still stop it. TusCore decides the traffic: who drives where, and who waits.

## The bridge protocol

The bridge calls `POST /api/ros2/bridge` (header `X-API-Key`) about 4 times a second:

```json
{"robot": "tote_amr_1", "x": 12.5, "y": 31.5, "yaw": 1.57, "nav": {"seq": 7, "status": "active", "remaining_m": 4.2}}
```

Answer:

```json
{"goal": {"seq": 8, "poses": [[14.5, 31.5, 0.0], [14.5, 27.5, -1.57]], "label": "pick box", "task": 412}, ...}
```

**How it works:**
- A goal with a new `seq` replaces the old one. The bridge cancels the old goal in Nav2 first.
- **Goal status values:** `idle`, `sent`, `active`, `succeeded`, `aborted`, `canceled`.
- **Connection:** the robot counts as connected while it has reported in the last 3 s. If the bridge stops, the twin
  robot carries on alone.
- **Other endpoints:**
  * `GET /api/ros2/status` lists the linked robots and the last goal results;
  * `POST /api/ros2/detach/{robot}` hands the robot back to its own vendor adapter.
