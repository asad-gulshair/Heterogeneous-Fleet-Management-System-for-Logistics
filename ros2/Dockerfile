# ROS 2 Humble + Gazebo (classic) + Nav2 + TurtleBot3, plus the TusCore bridge.
# Built and started by:  docker compose --profile ros2 up --build
FROM osrf/ros:humble-desktop
ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update && apt-get install -y --no-install-recommends \
      ros-humble-navigation2 ros-humble-nav2-bringup \
      ros-humble-turtlebot3-gazebo ros-humble-turtlebot3-description \
      ros-humble-gazebo-ros-pkgs curl \
    && rm -rf /var/lib/apt/lists/*
ENV TURTLEBOT3_MODEL=waffle \
    GAZEBO_MODEL_PATH=/opt/ros/humble/share/turtlebot3_gazebo/models \
    RMW_IMPLEMENTATION=rmw_fastrtps_cpp
WORKDIR /ros2
COPY tuscore_bridge.py fake_nav2.py start.sh ./
RUN chmod +x start.sh
CMD ["/ros2/start.sh"]
