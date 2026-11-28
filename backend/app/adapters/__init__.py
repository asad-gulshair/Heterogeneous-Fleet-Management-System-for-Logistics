"""Adapter registry. To add a vendor: write a VendorAdapter subclass, register it here,
then set `adapter: <kind>` for its robot type in config/warehouse.yaml. Nothing else changes."""
from .base import Bus, VendorAdapter, Wire
from .mavlink import MavlinkAdapter
from .rest import RestAdapter
from .ros2 import LINK, Ros2Link, Ros2Nav2Adapter
from .tcpjson import TcpJsonAdapter
from .vda5050 import Vda5050Adapter

REGISTRY = {c.kind: c for c in (Vda5050Adapter, RestAdapter, TcpJsonAdapter, MavlinkAdapter, Ros2Nav2Adapter)}


def build_adapters(cfg: dict, bus: Bus) -> dict:
    out = {key: REGISTRY[t["adapter"]](key, t, bus) for key, t in cfg["robot_types"].items()}
    for a in out.values():
        if isinstance(a, Ros2Nav2Adapter):
            a.height = int(cfg["height"])
    return out


__all__ = ["Bus", "VendorAdapter", "Wire", "REGISTRY", "build_adapters", "LINK", "Ros2Link", "Ros2Nav2Adapter"]
