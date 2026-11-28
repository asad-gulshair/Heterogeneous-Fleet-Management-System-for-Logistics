#!/usr/bin/env python3
"""tuscore_bridge - drives one ROS 2 robot through Nav2 on behalf of TusCore.

    ros2 run / python3 tuscore_bridge.py --ros-args -p tuscore_url:=http://tuscore:8000 \\
        -p api_key:=wms_... -p robot:=tote_amr_1

Every 0.25 s it reports the robot's real pose (TF map -> base_footprint, or /amcl_pose) and the state of the
current Nav2 goal to TusCore (POST /api/ros2/bridge, X-API-Key). The answer carries TusCore's latest goal for
this robot: a list of poses in the map frame. A new goal is sent to Nav2 as nav2_msgs/NavigateThroughPoses;
a goal that TusCore replaced is cancelled first. TusCore's twin robot waits at the end of each leg until this
bridge reports Nav2 SUCCEEDED, so the real robot paces the twin.

On start it reads the twin robot's pose (GET /api/ros2/spawn/<robot>) and publishes it on /initialpose so
AMCL starts localised. HTTP runs in its own thread; every ROS call happens on the executor thread.
"""
import json
import math
import queue
import threading
import time
import urllib.error
import urllib.request

import rclpy
from action_msgs.msg import GoalStatus
from geometry_msgs.msg import PoseStamped, PoseWithCovarianceStamped
from nav2_msgs.action import NavigateThroughPoses
from rclpy.action import ActionClient
from rclpy.node import Node

try:
    import tf2_ros
except ImportError:            # amcl_pose only
    tf2_ros = None

STATUS = {GoalStatus.STATUS_SUCCEEDED: "succeeded", GoalStatus.STATUS_ABORTED: "aborted",
          GoalStatus.STATUS_CANCELED: "canceled"}


def yaw_of(q):
    return math.atan2(2.0 * (q.w * q.z + q.x * q.y), 1.0 - 2.0 * (q.y * q.y + q.z * q.z))


def quat(yaw):
    return 0.0, 0.0, math.sin(yaw / 2.0), math.cos(yaw / 2.0)


class TusCoreBridge(Node):
    def __init__(self):
        super().__init__("tuscore_bridge")
        self.url = self.declare_parameter("tuscore_url", "http://localhost:8000").value.rstrip("/")
        self.key = self.declare_parameter("api_key", "").value
        self.robot = self.declare_parameter("robot", "tote_amr_1").value
        self.base = self.declare_parameter("base_frame", "base_footprint").value
        self.set_initial = self.declare_parameter("set_initial_pose", True).value
        self.period = float(self.declare_parameter("period_s", 0.25).value)
        self.pose = None                     # (x, y, yaw) in map
        self.cur = {"seq": None, "status": "idle", "remaining_m": None, "handle": None}
        self.goals = queue.Queue()
        self.lock = threading.Lock()
        self.nav = ActionClient(self, NavigateThroughPoses, "navigate_through_poses")
        self.create_subscription(PoseWithCovarianceStamped, "amcl_pose", self.on_amcl, 10)
        self.init_pub = self.create_publisher(PoseWithCovarianceStamped, "initialpose", 10)
        if tf2_ros:
            self.tf = tf2_ros.Buffer()
            self.tfl = tf2_ros.TransformListener(self.tf, self)
        self.create_timer(0.1, self.on_timer)
        self.spawn, self.init_sent = None, 0
        threading.Thread(target=self.http_loop, daemon=True).start()
        self.get_logger().info(f"TusCore bridge for {self.robot} -> {self.url}")

    # ------------------------------------------------------------------ HTTP (own thread)
    def call(self, method, path, body=None):
        req = urllib.request.Request(self.url + path, method=method,
                                     data=json.dumps(body).encode() if body is not None else None,
                                     headers={"X-API-Key": self.key, "Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=3) as r:
            return json.loads(r.read() or b"null")

    def http_loop(self):
        while rclpy.ok():
            try:
                if self.spawn is None and self.set_initial:
                    self.spawn = self.call("GET", f"/api/ros2/spawn/{self.robot}")
                with self.lock:
                    pose, cur = self.pose, dict(self.cur)
                if pose is not None:
                    ans = self.call("POST", "/api/ros2/bridge", {
                        "robot": self.robot, "x": pose[0], "y": pose[1], "yaw": pose[2], "source": "nav2",
                        "nav": {"seq": cur["seq"], "status": cur["status"], "remaining_m": cur["remaining_m"]}})
                    g = ans.get("goal")
                    if g and g["seq"] != cur["seq"]:
                        self.goals.put(g)
            except urllib.error.HTTPError as e:
                self.get_logger().error(f"TusCore answered {e.code}: {e.read()[:200]!r}", throttle_duration_sec=5)
            except Exception as e:                       # TusCore restarting, network ...
                self.get_logger().warn(f"TusCore not reachable: {e}", throttle_duration_sec=5)
            time.sleep(self.period)

    # ------------------------------------------------------------------ ROS (executor thread)
    def on_amcl(self, msg):
        p = msg.pose.pose
        if not tf2_ros or not self.tf.can_transform("map", self.base, rclpy.time.Time()):
            with self.lock:
                self.pose = (p.position.x, p.position.y, yaw_of(p.orientation))

    def on_timer(self):
        if tf2_ros:
            try:
                t = self.tf.lookup_transform("map", self.base, rclpy.time.Time())
                with self.lock:
                    self.pose = (t.transform.translation.x, t.transform.translation.y, yaw_of(t.transform.rotation))
            except Exception:
                pass
        if self.spawn and self.init_sent < 5 and (self.pose is None or self.init_sent == 0):
            self.publish_initial()
        try:
            g = self.goals.get_nowait()
        except queue.Empty:
            return
        self.send(g)

    def publish_initial(self):
        m = PoseWithCovarianceStamped()
        m.header.frame_id, m.header.stamp = "map", self.get_clock().now().to_msg()
        m.pose.pose.position.x, m.pose.pose.position.y = float(self.spawn["x"]), float(self.spawn["y"])
        (m.pose.pose.orientation.x, m.pose.pose.orientation.y, m.pose.pose.orientation.z,
         m.pose.pose.orientation.w) = quat(float(self.spawn.get("yaw", 0.0)))
        m.pose.covariance[0] = m.pose.covariance[7] = 0.25
        m.pose.covariance[35] = 0.07
        self.init_pub.publish(m)
        self.init_sent += 1
        self.get_logger().info(f"initial pose {self.spawn['x']:.2f}, {self.spawn['y']:.2f} (twin pose of {self.robot})")

    def send(self, g):
        old = self.cur.get("handle")
        if old is not None and self.cur["status"] in ("accepted", "active"):
            old.cancel_goal_async()
        if not self.nav.wait_for_server(timeout_sec=0.5):
            self.get_logger().warn("Nav2 navigate_through_poses not available yet", throttle_duration_sec=5)
            self.goals.put(g)                                 # try again on the next timer tick
            return
        goal = NavigateThroughPoses.Goal()
        for x, y, yaw in g["poses"]:
            ps = PoseStamped()
            ps.header.frame_id, ps.header.stamp = "map", self.get_clock().now().to_msg()
            ps.pose.position.x, ps.pose.position.y = float(x), float(y)
            (ps.pose.orientation.x, ps.pose.orientation.y, ps.pose.orientation.z, ps.pose.orientation.w) = quat(float(yaw))
            goal.poses.append(ps)
        seq = g["seq"]
        with self.lock:
            self.cur = {"seq": seq, "status": "sent", "remaining_m": None, "handle": None}
        self.get_logger().info(f"goal {seq}: {len(goal.poses)} poses -> {g.get('label')}")
        fut = self.nav.send_goal_async(goal, feedback_callback=lambda fb, s=seq: self.on_feedback(s, fb))
        fut.add_done_callback(lambda f, s=seq: self.on_accepted(s, f))

    def on_accepted(self, seq, fut):
        h = fut.result()
        with self.lock:
            if self.cur["seq"] != seq:
                return
            if not h.accepted:
                self.cur["status"] = "aborted"
                return
            self.cur.update(status="active", handle=h)
        h.get_result_async().add_done_callback(lambda f, s=seq: self.on_result(s, f))

    def on_feedback(self, seq, fb):
        with self.lock:
            if self.cur["seq"] == seq:
                self.cur["remaining_m"] = round(float(fb.feedback.distance_remaining), 2)

    def on_result(self, seq, fut):
        st = STATUS.get(fut.result().status, "aborted")
        with self.lock:
            if self.cur["seq"] == seq:
                self.cur.update(status=st, handle=None, remaining_m=0.0 if st == "succeeded" else self.cur["remaining_m"])
        self.get_logger().info(f"goal {seq}: {st}")


def main():
    rclpy.init()
    node = TusCoreBridge()
    try:
        rclpy.spin(node)
    except KeyboardInterrupt:
        pass
    node.destroy_node()
    rclpy.try_shutdown()


if __name__ == "__main__":
    main()
