#!/usr/bin/env python3
"""fake_nav2 - a stand-in for Nav2 + Gazebo, for testing the TusCore bridge on any machine with ROS 2.

It serves the same action as Nav2 (navigate_through_poses, nav2_msgs/NavigateThroughPoses), drives an
ideal robot along the poses at `speed` m/s, broadcasts TF map -> base_footprint and /amcl_pose, and starts at
the pose published on /initialpose. Feedback and results follow Nav2's messages, so the bridge cannot tell
the difference. For the real thing use the Docker setup (Gazebo + Nav2 + TurtleBot3).
"""
import math
import threading
import time

import rclpy
from geometry_msgs.msg import PoseWithCovarianceStamped, TransformStamped
from nav2_msgs.action import NavigateThroughPoses
from rclpy.action import ActionServer, CancelResponse, GoalResponse
from rclpy.callback_groups import ReentrantCallbackGroup
from rclpy.executors import MultiThreadedExecutor
from rclpy.node import Node

try:
    from tf2_ros import TransformBroadcaster
except ImportError:
    TransformBroadcaster = None


class FakeNav2(Node):
    def __init__(self):
        super().__init__("fake_nav2")
        self.speed = float(self.declare_parameter("speed", 0.5).value)
        self.x = self.y = self.yaw = 0.0
        self.lock = threading.Lock()
        cb = ReentrantCallbackGroup()
        self.srv = ActionServer(self, NavigateThroughPoses, "navigate_through_poses", self.execute,
                                goal_callback=lambda g: GoalResponse.ACCEPT,
                                cancel_callback=lambda g: CancelResponse.ACCEPT, callback_group=cb)
        self.create_subscription(PoseWithCovarianceStamped, "initialpose", self.on_init, 10, callback_group=cb)
        self.amcl = self.create_publisher(PoseWithCovarianceStamped, "amcl_pose", 10)
        self.tfb = TransformBroadcaster(self) if TransformBroadcaster else None
        self.create_timer(0.1, self.publish, callback_group=cb)
        self.get_logger().info("fake Nav2 ready (navigate_through_poses)")

    def on_init(self, m):
        with self.lock:
            p = m.pose.pose
            self.x, self.y = p.position.x, p.position.y
            self.yaw = math.atan2(2 * p.orientation.w * p.orientation.z, 1 - 2 * p.orientation.z ** 2)
        self.get_logger().info(f"initial pose {self.x:.2f}, {self.y:.2f}")

    def publish(self):
        with self.lock:
            x, y, yaw = self.x, self.y, self.yaw
        now = self.get_clock().now().to_msg()
        m = PoseWithCovarianceStamped()
        m.header.frame_id, m.header.stamp = "map", now
        m.pose.pose.position.x, m.pose.pose.position.y = x, y
        m.pose.pose.orientation.z, m.pose.pose.orientation.w = math.sin(yaw / 2), math.cos(yaw / 2)
        self.amcl.publish(m)
        if self.tfb:
            t = TransformStamped()
            t.header.frame_id, t.header.stamp, t.child_frame_id = "map", now, "base_footprint"
            t.transform.translation.x, t.transform.translation.y = x, y
            t.transform.rotation.z, t.transform.rotation.w = math.sin(yaw / 2), math.cos(yaw / 2)
            self.tfb.sendTransform(t)

    def execute(self, handle):
        poses = [(p.pose.position.x, p.pose.position.y) for p in handle.request.poses]
        fb = NavigateThroughPoses.Feedback()
        dt = 0.05
        for i, (tx, ty) in enumerate(poses):
            while True:
                if handle.is_cancel_requested:
                    handle.canceled()
                    return NavigateThroughPoses.Result()
                with self.lock:
                    dx, dy = tx - self.x, ty - self.y
                    d = math.hypot(dx, dy)
                    if d < 1e-3:
                        break
                    step = min(d, self.speed * dt)
                    self.x += dx / d * step
                    self.y += dy / d * step
                    self.yaw = math.atan2(dy, dx)
                    rest = d + sum(math.hypot(b[0] - a[0], b[1] - a[1]) for a, b in zip(poses[i:], poses[i + 1:]))
                fb.distance_remaining = float(rest)
                fb.number_of_poses_remaining = len(poses) - i
                handle.publish_feedback(fb)
                time.sleep(dt)
        handle.succeed()
        return NavigateThroughPoses.Result()


def main():
    rclpy.init()
    node = FakeNav2()
    ex = MultiThreadedExecutor()
    ex.add_node(node)
    try:
        ex.spin()
    except KeyboardInterrupt:
        pass
    rclpy.try_shutdown()


if __name__ == "__main__":
    main()
