"""Waypoint and lane map generated from the layout.

TusCore keeps two levels of map, as most fleet managers do:
  * the 1 m cell grid - fine-grained, used for path planning, cell reservation and collision checks;
  * the lane map built here - a graph of named nodes (aisle ends, station and charger access points,
    the waypoints the user drew) joined by drivable lanes. One-way lanes become one-way edges.

The lane map is what a person reads ("from Aisle A3 west end to Packing 1, 18 m, one-way") and what
vendor fleet systems exchange. GET /api/lanemap?format=lif exports it in the shape of VDA's Layout
Interchange Format (LIF), the companion of VDA 5050, so a vendor master control can import the same nodes and
edges that TusCore uses. Edge geometry comes from the planner, so every edge obeys the drawn traffic rules.
"""
from __future__ import annotations
import time

from .grid import cells_of
from .planner import astar
from .adapters.base import compress

K_NEAR = 4


def _center_free(grid, zone):
    z = grid.zones[zone]
    cx, cy = z["x"] + z["w"] // 2, z["y"] + z["h"] // 2
    free = [c for c in cells_of(z) if c in grid.reach]
    return min(free, key=lambda c: abs(c[0] - cx) + abs(c[1] - cy)) if free else None


def nodes_of(grid) -> list:
    out, seen = [], set()

    def add(nid, cell, kind, label):
        if cell is None or cell in seen or cell not in grid.reach:
            return
        seen.add(cell)
        out.append({"id": nid, "x": cell[0], "y": cell[1], "kind": kind, "label": label})

    for i, cells in enumerate(grid.aisles):
        if not cells:
            continue
        s = grid.rows[i]
        key = (lambda c: c[0]) if s["orient"] == "h" else (lambda c: c[1])
        a, b = min(cells, key=key), max(cells, key=key)
        name = f"A{i + 1}"
        end = ("west", "east") if s["orient"] == "h" else ("north", "south")
        add(f"{name}_{end[0][0].upper()}", a, "aisle_end", f"Aisle {name} {end[0]} end")
        add(f"{name}_{end[1][0].upper()}", b, "aisle_end", f"Aisle {name} {end[1]} end")
    for t, kind in (("packing", "station"), ("dock", "dock"), ("pallets", "pallets"), ("charging", "charging")):
        for z in grid.zones_of(t):
            add(z, _center_free(grid, z), kind, z.replace("_", " ").title())
    for name, c in grid.waypoints.items():
        add("wp_" + name.replace(" ", "_"), tuple(c), "waypoint", name)
    return out


def build(grid) -> dict:
    t0 = time.time()
    nodes = nodes_of(grid)
    at = {(n["x"], n["y"]): n["id"] for n in nodes}
    edges, done = [], set()
    for n in nodes:
        a = (n["x"], n["y"])
        near = sorted((m for m in nodes if m is not n), key=lambda m: abs(m["x"] - a[0]) + abs(m["y"] - a[1]))[:K_NEAR]
        for m in near:
            b = (m["x"], m["y"])
            if (n["id"], m["id"]) in done:
                continue
            done.add((n["id"], m["id"]))
            path = astar(grid, a, b)
            if path is None:
                continue
            if any(c in at for c in path[:-1]):           # runs through another node: that pair of edges covers it
                continue
            e = {"id": f"{n['id']}-{m['id']}", "from": n["id"], "to": m["id"], "length_m": len(path),
                 "nodes": [list(c) for c in compress(a, path)], "slow": any(c in grid.slow for c in path)}
            e["one_way"] = bool(grid.has_rules and _against_rule(grid, e))
            rev = next((x for x in edges if x["from"] == m["id"] and x["to"] == n["id"]), None)
            if rev is not None and not e["one_way"] and not rev["one_way"]:
                continue                                  # the same two-way lane, already listed once
            edges.append(e)
    return {"nodes": nodes, "edges": edges, "built_s": round(time.time() - t0, 3),
            "note": "Nodes and lanes for people and vendor systems; planning and reservation run on the 1 m grid."}


def _against_rule(grid, e):
    """True when the lane cannot be driven backwards: a drawn one-way rule forbids it."""
    cells = [tuple(c) for c in e["nodes"]]
    path = []
    for a, b in zip(cells, cells[1:]):
        dx, dy = (b[0] > a[0]) - (b[0] < a[0]), (b[1] > a[1]) - (b[1] < a[1])
        x, y = a
        while (x, y) != b:
            path.append(((x, y), (x + dx, y + dy)))
            x, y = x + dx, y + dy
    return any(not grid.can_move(b, a) for a, b in path)


def to_lif(lm: dict, grid, types: dict, site: str) -> dict:
    """VDA LIF-shaped export (layoutId, nodes with positions, edges with per-vehicle-type properties)."""
    H = grid.height
    vt = [k for k, t in types.items() if not t.get("flying")]
    pos = lambda x, y: {"x": round(x + 0.5, 3), "y": round(H - y - 0.5, 3)}   # same map frame as the ROS 2 adapter
    return {
        "metaInformation": {"projectIdentification": site, "creator": "TusCore", "exportTimestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                            "lifVersion": "1.0.0", "note": "1 m grid, origin bottom-left, x right, y up"},
        "layouts": [{
            "layoutId": "floor-0", "layoutName": site, "layoutVersion": "1",
            "nodes": [{"nodeId": n["id"], "nodeName": n["label"], "nodePosition": pos(n["x"], n["y"]),
                       "vehicleTypeNodeProperties": [{"vehicleTypeId": v} for v in vt]} for n in lm["nodes"]],
            "edges": [{"edgeId": e["id"], "startNodeId": e["from"], "endNodeId": e["to"], "length": e["length_m"],
                       "trajectory": [pos(*c) for c in e["nodes"]],
                       "vehicleTypeEdgeProperties": [{"vehicleTypeId": v, "maxSpeed": types[v].get("speed", 1.0) * (0.5 if e["slow"] else 1.0),
                                                      "rotationAllowed": True, "oneWay": e["one_way"]} for v in vt]}
                      for e in lm["edges"]],
        }],
    }
