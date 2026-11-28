"""Step 3: fleet sizing and payback, ROS 2 / Nav2 adapter, Gazebo world, lane map, layout assistant,
and unusual layouts.   python -m pytest -q"""
import concurrent.futures as cf
import json
import os
import sys
import time
import xml.dom.minidom

import pytest
import yaml

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from app import ros2_world   # noqa: E402
from app.adapters import Bus, LINK, Ros2Link, Ros2Nav2Adapter   # noqa: E402
from app.adapters.ros2 import to_grid, to_map   # noqa: E402
from app.assistant import suggest   # noqa: E402
from app.lanemap import build, to_lif   # noqa: E402
from app.layout import check_layout, compile_layout, suggest_traffic   # noqa: E402
from app.sim import Simulation   # noqa: E402
from app.sizing import SizingManager, economics   # noqa: E402

HERE = os.path.dirname(__file__)
CONFIG = os.path.join(HERE, "..", "..", "config")
DEMO = os.path.join(CONFIG, "warehouse.yaml")


def compiled(layout):
    cfg, rep = compile_layout(layout)
    return cfg, rep


def sim_of(layout, **kw):
    cfg, rep = compiled(layout)
    assert rep["ok"], [p["msg"] for p in rep["problems"] if p["level"] == "error"]
    p = os.path.join(os.environ["TUSCORE_DATA"], f"s3_{abs(hash(json.dumps(layout, sort_keys=True)))}.yaml")
    yaml.safe_dump(cfg, open(p, "w"), sort_keys=False)
    return Simulation(p, **kw)


# ------------------------------------------------------------------ fleet sizing
def test_sizing_finds_a_fleet_that_meets_the_target_and_prices_it():
    m = SizingManager(os.environ["TUSCORE_DATA"], lambda: cf.ThreadPoolExecutor(2))
    j = m.start(DEMO, target=95, load=1.0, hours=1, runs=1, econ=None)
    for _ in range(600):
        if m.get(j)["status"] != "running":
            break
        time.sleep(0.2)
    g = m.get(j)
    assert g["status"] == "done", g["error"]
    r = g["result"]
    rec = next(c for c in r["candidates"] if c["id"] == r["recommended"])
    assert rec["ok"] and rec["summary"]["on_time"] >= 95 and rec["summary"]["collisions"] == 0
    # every cheaper fleet that was simulated misses the target (the search really trimmed to the edge)
    price = r["catalog_cost"]
    cost = lambda c: sum(n * price[t] for t, n in c["counts"].items())
    trims = [c for c in r["candidates"] if cost(c) < cost(rec) and any(t.startswith("-1") for t in c["tags"])]
    assert trims and all(not c["ok"] for c in trims)
    e = next(x for x in r["economics"]["rows"] if x["id"] == rec["id"])
    assert e["capex"] == round(cost(rec) * 1.2)                    # hardware + 20 % integration
    assert e["payback_months"] == pytest.approx(e["capex"] / e["net_year"] * 12, rel=0.01)
    assert r["notes"] and m.latest()["recommended"] == rec["id"]


def test_economics_follow_the_inputs():
    r = {"meta": {"shift_hours": 8}, "candidates": [{"id": 0, "counts": {"tote_amr": 2},
         "summary": {"energy_kwh": 10.0, "by_kind": {"box_pick": 100}}}]}
    a = economics(r, {}, {"tote_amr": 30000})["rows"][0]
    assert a["hardware"] == 60000 and a["capex"] == 72000
    assert a["saving_year"] == round(100 * 1 / 60 * 25 * 500)       # 100 picks x 1 min x 25/h x 500 shifts
    assert a["opex_year"] == round(60000 * 0.08 + 2 * 1500 + 10 * 0.25 * 500)
    b = economics(r, {"labour_per_hour": 50, "unit_cost": {"tote_amr": 10000}}, {"tote_amr": 30000})["rows"][0]
    assert abs(b["saving_year"] - 2 * a["saving_year"]) <= 1 and b["hardware"] == 20000 and b["payback_months"] < a["payback_months"]
    c = economics(r, {"labour_per_hour": 0.1}, {"tote_amr": 30000})["rows"][0]
    assert c["payback_months"] is None                              # never pays back: said so, not a negative number
    r4 = dict(r, meta={"shift_hours": 4})                           # a 4 h simulated shift counts twice for an 8 h real one
    d = economics(r4, {}, {"tote_amr": 30000})["rows"][0]
    assert abs(d["saving_year"] - 2 * a["saving_year"]) <= 1 and d["people_per_shift"] == pytest.approx(a["people_per_shift"] * 2, abs=0.1)


def test_sizing_and_fleet_api():
    from fastapi.testclient import TestClient
    from app import main
    c = TestClient(main.app)
    assert c.get("/api/sizing/defaults").json()["unit_cost"]["tote_amr"] == 35000
    j = c.post("/api/sizing", json={"shift_hours": 1, "runs": 1, "load_factor": 1.0}).json()["job"]
    for _ in range(600):
        s = c.get(f"/api/sizing/{j}").json()
        if s["status"] != "running":
            break
        time.sleep(0.2)
    assert s["status"] == "done", s
    r = c.post("/api/sizing/economics", json={"econ": {"currency": "$", "labour_per_hour": 40}}).json()
    assert r["economics"]["assumptions"]["currency"] == "$"
    rec = next(x for x in r["candidates"] if x["id"] == r["recommended"])
    out = c.post("/api/sim/fleet", json={"robot_counts": rec["counts"]}).json()
    assert out["robots"] == sum(rec["counts"].values())
    c.post("/api/sim/reset", json={})                               # a restart keeps the chosen fleet
    assert len(main.sim.robots) == sum(rec["counts"].values())
    assert c.post("/api/sim/fleet", json={"robot_counts": {"nope": 1}}).status_code == 422


# ------------------------------------------------------------------ ROS 2 / Nav2
def test_map_frame_round_trip_and_goal_encoding():
    for x, y in ((0, 0), (12, 7), (59, 39)):
        assert to_grid(*to_map(x, y, 40), 40) == (x, y)
    link = Ros2Link()
    a = Ros2Nav2Adapter("tote_amr", {"vendor": "v"}, Bus(), height=40, link=link)

    class R:  # minimal robot
        id, cell, pos, battery = "r1", (2, 3), (2.0, 3.0), 90.0
    path = [(3, 3), (4, 3), (4, 4), (4, 5)]
    got_path, target = a.send_order(0, R, path, (4, 5), "pick box", 7)
    assert got_path == path and target == (4, 5)
    g = link.goals["r1"]
    assert g["poses"][-1][:2] == list(to_map(4, 5, 40)) and len(g["poses"]) == 2    # corners only
    assert g["poses"][0][2] == pytest.approx(-1.5708, abs=1e-3)       # first leg points down the grid = -y in map


def test_twin_waits_for_nav2_and_handles_abort():
    link = Ros2Link()
    s = Simulation(DEMO, seed=2)
    assert s.ros_attach("tote_amr_1", link) and not s.ros_attach("drone_1", link)
    r = s.robots["tote_amr_1"]
    s.add_order("box_pick")
    for _ in range(4000):                                           # no bridge: the twin runs alone
        s.tick(0.1)
        if r.task_id is not None and r.path:
            break
    assert r.path, "robot got no route"
    link.report(r.id, {"x": 0, "y": 0, "nav": {"seq": link.goals[r.id]["seq"], "status": "active"}})
    for _ in range(3000):                                           # bridge connected, Nav2 still driving
        link.states[r.id]["seen"] = time.time()
        s.tick(0.1)
        if not r.path:
            break
    seq = link.goals[r.id]["seq"]
    for _ in range(20):
        link.states[r.id]["seen"] = time.time()
        s.tick(0.1)
    assert r.state == "moving" and not r.path and s._robot_dict(r)["ros"]["holding"]     # waits for the real robot
    link.report(r.id, {"x": 0, "y": 0, "nav": {"seq": seq, "status": "aborted"}})
    s.tick(0.1)
    assert r.state != "moving" or r.path                            # released: the shift never hangs on Nav2
    assert any("Nav2 aborted" in e["msg"] for e in s.events.recent(30))
    assert s.ros_detach("tote_amr_1") and r.interface != "ROS 2 / Nav2"


def test_bridge_api_links_a_robot_and_serves_world_and_map():
    from fastapi.testclient import TestClient
    from app import main
    c = TestClient(main.app)
    c.post("/api/sim/layout", json={"name": "warehouse.yaml"})
    rid = "tote_amr_3"
    sp = c.get(f"/api/ros2/spawn/{rid}").json()
    assert sp["frame"] == "map" and sp["width_m"] == 60
    a = c.post("/api/ros2/bridge", json={"robot": rid, "x": sp["x"], "y": sp["y"], "nav": {"status": "idle"}}).json()
    assert a["robot"] == rid and main.sim.robots[rid].interface == "ROS 2 / Nav2"
    st = c.get("/api/ros2/status").json()
    assert st["robots"][0]["robot"] == rid and st["robots"][0]["connected"]
    assert c.post("/api/ros2/bridge", json={"robot": "drone_1", "x": 0, "y": 0}).status_code == 422
    assert c.post("/api/ros2/bridge", json={"robot": "nope", "x": 0, "y": 0}).status_code == 404
    xml.dom.minidom.parseString(c.get("/api/ros2/world.sdf").text)
    pgm = c.get("/api/ros2/map.pgm").content
    assert pgm.startswith(b"P5\n") and b"1200 800" in pgm[:60]
    assert "resolution: 0.05" in c.get("/api/ros2/map.yaml").text
    c.post(f"/api/ros2/detach/{rid}")
    LINK.forget(rid)


def test_nav2_map_marks_racks_walls_and_nogo_and_world_merges_boxes():
    s = Simulation(DEMO, seed=1)
    g = s.grid
    pgm = ros2_world.map_pgm(g)
    head, body = pgm.split(b"255\n", 1)
    w = g.width * 20
    px = lambda cx, cy: body[(cy * 20 + 10) * w + cx * 20 + 10]
    rack = next(iter(g.blocked - g.hard))
    free = next(c for c in g.reach if c not in g.blocked)
    assert px(*rack) == 0 and px(*free) == 254
    sdf = ros2_world.world_sdf(g)
    assert sdf.count('<model name="rack_') == len(ros2_world.rectangles(g.blocked - g.hard)) <= len(g.rows)


# ------------------------------------------------------------------ lane map
def test_lane_map_has_aisle_station_nodes_and_one_way_lanes():
    lay = json.load(open(os.path.join(CONFIG, "layouts", "l-shaped-crossdock.json"), encoding="utf-8"))
    lay["elements"] += suggest_traffic(lay)["elements"]
    s = sim_of(lay, seed=1)
    lm = build(s.grid)
    kinds = {n["kind"] for n in lm["nodes"]}
    assert {"aisle_end", "station", "dock", "charging"} <= kinds
    ids = {n["id"] for n in lm["nodes"]}
    assert all(e["from"] in ids and e["to"] in ids and e["length_m"] > 0 for e in lm["edges"])
    one = [e for e in lm["edges"] if e["one_way"]]
    assert one
    from app.lanemap import _against_rule
    assert all(_against_rule(s.grid, e) for e in one)              # driving a one-way lane backwards breaks a rule
    assert not any(_against_rule(s.grid, e) for e in lm["edges"] if not e["one_way"])
    lif = to_lif(lm, s.grid, s.cfg["robot_types"], "L")
    L0 = lif["layouts"][0]
    assert len(L0["nodes"]) == len(lm["nodes"]) and len(L0["edges"]) == len(lm["edges"])
    assert "drone" not in {p["vehicleTypeId"] for p in L0["edges"][0]["vehicleTypeEdgeProperties"]}


# ------------------------------------------------------------------ layout assistant
@pytest.mark.parametrize("W,H", [(30, 24), (60, 40), (96, 60)])
def test_layout_assistant_gives_three_valid_simulated_options(W, H):
    r = suggest(W, H, None, None, hours=0.5)
    assert [o["key"] for o in r["options"]] == ["A", "B", "C"]
    for o in r["options"]:
        assert o["ok"], o["errors"]
        assert o["kpis"]["collisions"] == 0 and o["kpis"]["permanent"] == 0 and o["kpis"]["orders_per_hour"] > 0
        assert check_layout(o["layout"])["ok"]
    a, c = r["options"][0], r["options"][2]
    assert a["positions"] > c["positions"]                          # storage first really stores more


# ------------------------------------------------------------------ unusual layouts
def L(W, H, els, robots=None, orders=None):
    return {"name": "odd", "width_m": W, "height_m": H, "elements": [dict(e, id=f"e{i}") for i, e in enumerate(els)],
            "robots": robots or {"tote_amr": 4, "scissor_lift": 1, "pallet_stacker": 1, "drone": 1},
            "orders": orders or {"box_pick": 80, "high_pick": 20, "pallet_move": 10, "inventory_scan": 4}}


R = lambda x, y, w, h, **k: {"type": "rack", "x": x, "y": y, "w": w, "h": h, **k}
Z = lambda t, x, y, w, h: {"type": t, "x": x, "y": y, "w": w, "h": h}

ODD = {
    "one long corridor": L(70, 12, [R(4, 2, 60, 2), R(4, 8, 60, 2), Z("packing", 66, 4, 3, 3), Z("charging", 0, 4, 3, 4),
                                    Z("pallet_area", 66, 0, 4, 3), Z("dock", 66, 9, 4, 3)]),
    "rooms with doors": L(50, 36, [Z("wall", 24, 0, 1, 15), Z("wall", 24, 17, 1, 19), Z("wall", 0, 18, 22, 1), Z("wall", 25, 18, 19, 1),
                                   R(3, 3, 18, 2), R(3, 8, 18, 2), R(28, 3, 18, 2), R(28, 22, 18, 2), Z("packing", 3, 26, 6, 4),
                                   Z("charging", 12, 26, 8, 5), Z("pallet_area", 30, 28, 8, 5), Z("dock", 41, 28, 6, 5)]),
    "vertical racks and no-go maze": L(48, 40, [R(4, 4, 2, 24), R(9, 4, 2, 24), R(14, 4, 2, 24), Z("nogo", 20, 0, 6, 30),
                                                Z("nogo", 30, 10, 6, 30), Z("packing", 40, 2, 5, 4), Z("charging", 4, 33, 12, 5),
                                                Z("pallet_area", 40, 20, 6, 6), Z("dock", 40, 32, 6, 6)]),
    "tiny site": L(16, 12, [R(2, 2, 8, 1), Z("packing", 12, 2, 3, 3), Z("charging", 2, 8, 6, 3)],
                   robots={"tote_amr": 2, "scissor_lift": 0, "pallet_stacker": 0, "drone": 0},
                   orders={"box_pick": 30, "high_pick": 0, "pallet_move": 0, "inventory_scan": 0}),
    "huge site, few robots": L(150, 100, [R(10, 10 + 4 * i, 100, 2) for i in range(15)] + [
        Z("packing", 120, 10, 6, 4), Z("packing", 120, 40, 6, 4), Z("charging", 10, 90, 20, 6),
        Z("pallet_area", 130, 60, 12, 10), Z("dock", 130, 85, 12, 10)]),
}


@pytest.mark.parametrize("name", sorted(ODD))
def test_unusual_layouts_run_safely_in_both_modes(name):
    rep = check_layout(ODD[name])
    errors = [p["msg"] for p in rep["problems"] if p["level"] == "error"]
    assert not errors, errors
    for mode in ("tuscore", "separate"):
        k = sim_of(ODD[name], seed=5, mode=mode, overrides={"shift_hours": 1}).run_headless()
        assert k["collisions"] == 0 and k["permanent_deadlocks"] == 0, (name, mode, k)
        assert k["completed"] > 0


def test_impossible_layouts_are_reported_not_crashed():
    empty = L(40, 30, [])
    walled = L(40, 30, [Z("wall", 0, 14, 40, 1), R(4, 4, 20, 2), Z("packing", 4, 20, 5, 4), Z("charging", 20, 20, 8, 4)])
    no_robots = L(40, 30, [R(4, 4, 20, 2), Z("packing", 4, 20, 5, 4), Z("charging", 20, 20, 8, 4)],
                  robots={"tote_amr": 0, "scissor_lift": 0, "pallet_stacker": 0, "drone": 0})
    for lay in (empty, walled, no_robots):
        rep = check_layout(lay)
        assert not rep["ok"] and rep["problems"]
