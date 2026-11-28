"""ROS 2 / Nav2 adapter: TusCore drives a real ROS 2 robot (Gazebo or hardware) through Nav2.

    TusCore (this process)                      ROS 2 side (ros2/ folder, runs in Docker or on Linux)
    ----------------------                      ------------------------------------------------------
    allocator + planner -> path of cells        tuscore_bridge node (rclpy)
    Ros2Nav2Adapter.encode_order                  POST /api/ros2/bridge every 0.25 s: real pose + Nav2 status
      -> nav2_msgs/NavigateThroughPoses goal  <-  answer: the next goal (poses in the map frame) or a cancel
      -> Ros2Link (goal queue per robot)          -> ActionClient navigate_through_poses -> Nav2 -> Gazebo robot

TusCore never imports rclpy, so the console still runs on Windows without ROS. The bridge talks plain HTTP
with the WMS API key, so it works across Docker, WSL2 or another machine.

Frames: one grid cell is 1 m. Cell (x, y) - y grows downwards on the console - has its centre at
map-frame X = x + 0.5, Y = H - y - 0.5 (ROS map frame: y up, origin at the bottom-left corner of the floor).
The Gazebo world and the Nav2 occupancy map are generated from the same TusCore map (ros2_world.py), so the
twin, Nav2 and Gazebo share one frame.

The twin waits for the real robot: when the simulated robot reaches the end of a leg while the bridge is
connected, it holds there until Nav2 reports SUCCEEDED for that leg (or ABORTED/CANCELED, which is logged
and released so the shift never hangs). Without a bridge the robot simply runs in the twin.
"""
from __future__ import annotations
import math
import threading
import time

from .base import VendorAdapter, Wire, compress, expand

FRESH_S = 3.0                  # bridge counts as connected if it reported within this many wall-clock seconds
DONE = ("succeeded", "aborted", "canceled")


def to_map(x: float, y: float, height: int) -> tuple:
    return x + 0.5, height - y - 0.5


def to_grid(X: float, Y: float, height: int) -> tuple:
    return X - 0.5, height - Y - 0.5


class Ros2Link:
    """Goal queue and last state per ROS-driven robot. Shared by the adapter (sim thread / event loop)
    and the HTTP endpoint the bridge calls; guarded by a lock."""

    def __init__(self):
        self.lock = threading.Lock()
        self.goals: dict = {}          # rid -> {"seq", "poses", "label", "task", "issued"}
        self.states: dict = {}         # rid -> last report from the bridge (+ "seen" wall time)
        self.seq = 0
        self.log: list = []

    def push_goal(self, rid: str, poses: list, label: str, task) -> int:
        with self.lock:
            self.seq += 1
            self.goals[rid] = {"seq": self.seq, "poses": poses, "label": label, "task": task, "issued": time.time()}
            return self.seq

    def report(self, rid: str, state: dict) -> dict | None:
        with self.lock:
            state = dict(state, seen=time.time())
            prev = self.states.get(rid, {})
            self.states[rid] = state
            nav = state.get("nav") or {}
            if nav.get("status") != (prev.get("nav") or {}).get("status") and nav.get("status"):
                self.log.append((time.time(), rid, nav.get("seq"), nav.get("status")))
                del self.log[:-200]
            g = self.goals.get(rid)
            return dict(g) if g else None

    def connected(self, rid: str) -> bool:
        st = self.states.get(rid)
        return bool(st) and time.time() - st["seen"] < FRESH_S

    def nav(self, rid: str) -> dict:
        return (self.states.get(rid) or {}).get("nav") or {}

    def view(self, rid: str, height: int) -> dict | None:
        st = self.states.get(rid)
        if not st:
            return None
        gx, gy = to_grid(st.get("x", 0.0), st.get("y", 0.0), height)
        return {"connected": self.connected(rid), "x": round(gx, 2), "y": round(gy, 2),
                "yaw": round(st.get("yaw", 0.0), 3), "nav": self.nav(rid), "goal": (self.goals.get(rid) or {}).get("seq"),
                "age": round(time.time() - st["seen"], 1), "source": st.get("source", "nav2")}

    def forget(self, rid: str):
        with self.lock:
            self.goals.pop(rid, None)
            self.states.pop(rid, None)


LINK = Ros2Link()


class Ros2Nav2Adapter(VendorAdapter):
    kind, protocol = "ros2_nav2", "ROS 2 / Nav2"

    def __init__(self, type_key: str, type_cfg: dict, bus, height: int = 0, link: Ros2Link = LINK):
        super().__init__(type_key, type_cfg, bus)
        self.height, self.link = height, link
        self.last_seq: dict = {}

    def poses(self, nodes: list) -> list:
        """Corner cells -> [X, Y, yaw] in the map frame; yaw points along the next leg."""
        out = []
        for i, (x, y) in enumerate(nodes):
            X, Y = to_map(x, y, self.height)
            if i + 1 < len(nodes):
                nX, nY = to_map(*nodes[i + 1], self.height)
            elif i > 0:
                pX, pY = to_map(*nodes[i - 1], self.height)
                nX, nY = X + (X - pX), Y + (Y - pY)
            else:
                nX, nY = X + 1, Y
            out.append([round(X, 3), round(Y, 3), round(math.atan2(nY - Y, nX - X), 4)])
        return out

    def encode_order(self, now, robot, path, target, label, task_id):
        nodes = compress(robot.cell, path)
        poses = self.poses(nodes)[1:] if len(nodes) > 1 else self.poses(nodes)
        seq = self.link.push_goal(robot.id, poses, label, task_id)
        self.last_seq[robot.id] = seq
        goal = {"action": f"/{robot.id}/navigate_through_poses", "type": "nav2_msgs/action/NavigateThroughPoses",
                "goal_seq": seq, "header": {"frame_id": "map"},
                "poses": [{"position": {"x": p[0], "y": p[1]}, "yaw": p[2]} for p in poses],
                "behavior_tree": "", "on_arrival": label, "order": task_id}
        bridged = self.link.connected(robot.id)
        msgs = [Wire(self.protocol, f"send_goal /{robot.id}/navigate_through_poses", goal, "out")]
        msgs.append(Wire(self.protocol, "goal queued for tuscore_bridge" if bridged else "no bridge - twin runs alone",
                         {"goal_seq": seq, "bridge": bridged}, "in"))
        return msgs

    def decode_order(self, msgs, start):
        pts = [tuple(int(round(v)) for v in to_grid(p["position"]["x"], p["position"]["y"], self.height))
               for p in msgs[0].payload["poses"]]
        if pts and pts[0] != tuple(start):
            pts = [tuple(start)] + pts
        path = expand(pts)
        return path, (pts[-1] if path else None)

    def encode_state(self, now, robot):
        v = self.link.view(robot.id, self.height) if self.link.connected(robot.id) else None
        if v:
            X, Y = to_map(v["x"], v["y"], self.height)
            body = {"source": "nav2 (real robot)", "pose": {"x": round(X, 2), "y": round(Y, 2), "yaw": v["yaw"]},
                    "nav2": v["nav"].get("status", "idle"), "battery_pct": round(robot.battery, 1)}
        else:
            X, Y = to_map(*robot.pos, self.height)
            body = {"source": "twin (no bridge)", "pose": {"x": round(X, 2), "y": round(Y, 2), "yaw": 0.0},
                    "nav2": "offline", "battery_pct": round(robot.battery, 1)}
        return [Wire(self.protocol, f"/{robot.id}/amcl_pose + /{robot.id}/navigate_through_poses/_action/status", body, "in")]

    def decode_state(self, msgs):
        p = msgs[0].payload
        gx, gy = to_grid(p["pose"]["x"], p["pose"]["y"], self.height)
        return {"x": round(gx, 2), "y": round(gy, 2), "battery": p["battery_pct"], "driving": p["nav2"] == "active",
                "charging": False, "error": p["nav2"] == "aborted", "nav2": p["nav2"], "source": p["source"]}

    def hold(self, robot) -> str | None:
        """Should the twin robot wait at the end of its leg for the real one? Returns the Nav2 status to
        report when the leg ended without success (so the caller can log it), 'wait' to hold, None to go on."""
        seq = self.last_seq.get(robot.id)
        if seq is None or not self.link.connected(robot.id):
            return None
        nav = self.link.nav(robot.id)
        if nav.get("seq") != seq or nav.get("status") not in DONE:
            return "wait"
        return None if nav["status"] == "succeeded" else nav["status"]

    def status(self, now) -> dict:
        st = super().status(now)
        st["bridges"] = sum(1 for rid in self.last_seq if self.link.connected(rid))
        return st
