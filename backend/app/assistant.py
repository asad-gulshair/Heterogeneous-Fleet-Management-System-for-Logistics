"""Layout assistant: three ready-to-edit layout options for a given floor size, each checked and simulated.

The options follow three common warehouse design patterns:
  A  Storage first   long parallel rack rows over most of the floor - the most pick positions.
  B  Cross-aisle     the same racks split by a 4 m cross-aisle - shorter trips, more ways round a busy aisle.
  C  Short travel    fewer, shorter rows close to packing; packing and docks on one wall (U-flow) - the
                     fastest cycle times when storage is not the bottleneck.
Every aisle is 2 m so the TL-65 scissor lift fits everywhere. Each option is compiled with the same checks
as the designer and simulated for one hour with the same robots and orders, so the options can be compared
on numbers, not looks.
"""
from __future__ import annotations
import concurrent.futures as cf
import json
import tempfile
from pathlib import Path

from .layout import check_layout

MIN_W, MIN_H, MAX_W, MAX_H = 30, 24, 150, 100
LEVELS = 4


def _el(i, t, x, y, w, h, **kw):
    return {"id": f"{t}_{i}", "type": t, "x": int(x), "y": int(y), "w": int(w), "h": int(h), **kw}


def _service(W, H, flow_u: bool):
    """Packing, charging, pallet area and dock along the walls. U-flow puts packing and docks on the bottom
    wall together; otherwise the pallet area sits top-right. Sizes shrink to fit small floors."""
    out = []
    dw = max(6, min(12, int(W * 0.18)))
    dock_x = W - dw - 2
    room = dock_x - 2 - 3                                # bottom strip left of the dock
    pw, cw = 6, max(6, min(14, int(W * 0.22)))
    n_pack = max(1, min(3, (room - cw) // (pw + 3)))
    for i in range(n_pack):
        out.append(_el(i + 1, "packing", 3 + i * (pw + 3), H - 6, pw, 4))
    cx = 3 + n_pack * (pw + 3)
    cw = max(5, min(cw, dock_x - 2 - cx))
    out.append(_el(1, "charging", cx, H - 6, cw, 5))
    out.append(_el(1, "dock", dock_x, H - 7, dw, 6))
    if flow_u:
        out.append(_el(1, "pallet_area", dock_x, H - 7 - 10, dw, 8))
    else:
        out.append(_el(1, "pallet_area", dock_x, 3, dw, max(6, int(H * 0.3))))
    return out


def _racks(x0, x1, y0, y1, cross: bool, aisle=2, depth=2, gap=4):
    out, y, i = [], y0, 0
    while y + depth <= y1:
        if cross and x1 - x0 > 2 * 8 + gap:
            mid = (x0 + x1) // 2
            out.append(_el(i := i + 1, "rack", x0, y, mid - gap // 2 - x0, depth, levels=LEVELS))
            out.append(_el(i := i + 1, "rack", mid + gap - gap // 2, y, x1 - (mid + gap - gap // 2), depth, levels=LEVELS))
        else:
            out.append(_el(i := i + 1, "rack", x0, y, x1 - x0, depth, levels=LEVELS))
        y += depth + aisle
    return out


def options(W: int, H: int) -> list:
    W, H = max(MIN_W, min(MAX_W, int(W))), max(MIN_H, min(MAX_H, int(H)))
    right = max(6, min(12, int(W * 0.18))) + 6          # keep the pallet / dock side free
    x0, x1 = 4, W - right - 2
    y0, y1 = 3, H - 10                                   # leave the bottom for packing and charging
    short = x0 + max(10, int((x1 - x0) * 0.6))
    return [
        {"key": "A", "name": "Storage first",
         "why": "Long parallel rack rows over most of the floor: the most pick positions.",
         "elements": _racks(x0, x1, y0, y1, cross=False) + _service(W, H, False)},
        {"key": "B", "name": "Cross-aisle",
         "why": "The same rows split by a 4 m cross-aisle: shorter trips and a way round a busy aisle.",
         "elements": _racks(x0, x1, y0, y1, cross=True) + _service(W, H, False)},
        {"key": "C", "name": "Short travel (U-flow)",
         "why": "Shorter rows close to packing, packing and docks on one wall: the fastest cycle times.",
         "elements": _racks(x0, short, y0 + 2, y1, cross=False, aisle=3) + _service(W, H, True)},
    ]


def _positions(layout) -> int:
    """Pick positions: bays along both long faces x levels."""
    return sum(max(e["w"], e["h"]) * 2 * e.get("levels", LEVELS) for e in layout["elements"] if e["type"] == "rack")


def _sim(args):
    cfg, hours = args
    from .sim import Simulation
    with tempfile.NamedTemporaryFile("w", suffix=".yaml", delete=False) as f:
        json.dump(cfg, f)                                # JSON is valid YAML
        path = f.name
    try:
        k = Simulation(path, seed=1, overrides={"shift_hours": hours}).run_headless()
    finally:
        Path(path).unlink(missing_ok=True)
    return {"orders_per_hour": k["orders_per_hour"], "avg_cycle": k["avg_cycle"], "on_time": k["on_time_pct"],
            "served": k["served_pct"], "traffic_min": k["traffic_delay_min"], "utilization": k["utilization"],
            "collisions": k["collisions"], "permanent": k["permanent_deadlocks"]}


def suggest(W: int, H: int, robots: dict | None, orders: dict | None, executor=None, hours: float = 1.0) -> dict:
    opts = options(W, H)
    W, H = max(MIN_W, min(MAX_W, int(W))), max(MIN_H, min(MAX_H, int(H)))
    runs = []
    for o in opts:
        layout = {"schema": "tuscore.layout/1", "name": f"{o['name']} {W}x{H} m", "width_m": W, "height_m": H,
                  "grid_m": 1, "elements": o["elements"], "robots": dict(robots or {}), "orders": dict(orders or {}),
                  "description": f"Layout assistant option {o['key']}: {o['why']}"}
        rep = check_layout(layout)
        cfg = rep.pop("config")
        o.update(layout=layout, ok=rep["ok"], errors=[p["msg"] for p in rep.get("problems", []) if p["level"] == "error"][:3],
                 warnings=len([p for p in rep.get("problems", []) if p["level"] == "warning"]),
                 positions=_positions(layout), racks=sum(1 for e in o["elements"] if e["type"] == "rack"))
        runs.append((o, cfg))
    todo = [(cfg, hours) for o, cfg in runs if o["ok"]]
    pool = executor or cf.ThreadPoolExecutor(3)
    res = list(pool.map(_sim, todo))
    it = iter(res)
    for o, cfg in runs:
        o["kpis"] = next(it) if o["ok"] else None
        o.pop("elements", None)
    if runs[1][0]["racks"] == runs[0][0]["racks"]:
        runs[1][0]["note"] = "The floor is too narrow to split the rows, so this is the same as option A."
    good = [o for o, _ in runs if o["kpis"]]
    if good:
        max(good, key=lambda o: o["positions"])["best"] = "most storage"
        min(good, key=lambda o: o["kpis"]["avg_cycle"])["best"] = (
            "fastest" if "best" not in min(good, key=lambda o: o["kpis"]["avg_cycle"]) else "most storage, fastest")
    return {"width_m": W, "height_m": H, "hours": hours, "options": [o for o, _ in runs]}
