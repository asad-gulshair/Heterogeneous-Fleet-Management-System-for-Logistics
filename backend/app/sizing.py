"""Fleet sizing: how many robots of each type does this site need, what does it cost and when does it pay back?

Method (marginal analysis by simulation, the usual way fleets are sized in intralogistics):
  1. Simulate the site's current fleet: full shifts at the chosen peak volume, several seeds. Every
     candidate fleet sees exactly the same orders (same seeds), so only the fleet differs.
  2. Grow: while the service target is missed, add ONE robot to the busiest type and simulate again.
  3. Trim: while the target is met, try every fleet with one robot less (in parallel) and keep the one
     that saves the most money and still meets the target.
  4. The last fleet that meets the target is the recommendation: the cheapest fleet that carries the peak
     in this search. One more robot on the busiest type is simulated to show the headroom it buys.
Starting from the current fleet keeps every simulated fleet near the answer, so the search takes about a
minute instead of simulating hopelessly overloaded fleets.

Service target (all must hold, averaged over the seeds):
  * on-time %  >= target   (orders finished within the site's SLA)
  * served %   >= 98 %     (orders placed at least one SLA before the shift end that were finished in the shift;
                            orders placed in the last minutes cannot finish in any fleet, so they do not count)
  * zero permanent deadlocks and zero collisions

Economics are a separate pure function, so the customer can change prices and labour figures and get
the payback again without re-running a single simulation.
"""
from __future__ import annotations
import concurrent.futures as cf
import copy
import json
import statistics
import threading
import time
import uuid
from pathlib import Path

import yaml

from .sim import Simulation

SERVED_MIN = 98.0
MAX_STEPS = 30
MAX_PER_TYPE = 40
KIND_LABEL = {"box_pick": "Box pick", "high_pick": "High-shelf pick", "pallet_move": "Pallet move",
              "inventory_scan": "Inventory scan", "transport": "Transport"}

# Default economics. Every figure is an input on the Fleet sizing page and in the API.
DEFAULT_ECON = {
    "currency": "€",
    "labour_per_hour": 25.0,          # fully loaded cost of one warehouse worker hour
    "manual_min": {                   # person-minutes for the same job without robots (~60 lines/h manual picking,
        "box_pick": 1.0, "high_pick": 3.0, "pallet_move": 4.0,      # reach truck / ladder, forklift trip,
        "inventory_scan": 15.0, "transport": 2.0},                   # counting one rack row by hand)
    "shifts_per_year": 500,           # 2 shifts x 250 days
    "hours_per_shift": 8.0,           # a real shift; simulated shifts (often shorter, for speed) are scaled to it
    "integration_pct": 20.0,          # one-off: installation, WMS integration, commissioning (% of hardware)
    "maintenance_pct": 8.0,           # per year, % of hardware
    "software_per_robot": 1500.0,     # per robot per year (fleet manager licence, support)
    "energy_per_kwh": 0.25,
    "years": 5,
    "unit_cost": {},                  # per robot type; empty = the price in the robot catalog
}


def _eval(args):
    """One shift. Top-level so it runs in a worker process."""
    path, counts, seed, hours, load = args
    sim = Simulation(path, seed=seed, mode="tuscore",
                     overrides={"robot_counts": counts, "shift_hours": hours, "load_factor": load})
    k = sim.run_headless()
    served = k["served_pct"]
    return {"seed": seed, "on_time": k["on_time_pct"], "served": served, "orders_per_hour": k["orders_per_hour"],
            "avg_wait": k["avg_wait"], "avg_cycle": k["avg_cycle"], "utilization": k["utilization"],
            "energy_kwh": k["energy_kwh"], "permanent": k["permanent_deadlocks"], "collisions": k["collisions"],
            "created": k["created"], "completed_in_shift": k["completed_in_shift"],
            "by_kind": k["by_kind"], "util_by_type": k["util_by_type"], "traffic_min": k["traffic_delay_min"]}


def _mean(rows, key):
    return round(statistics.fmean(r[key] for r in rows), 1)


def summarize(rows: list) -> dict:
    out = {k: _mean(rows, k) for k in ("on_time", "served", "orders_per_hour", "avg_wait", "avg_cycle",
                                       "utilization", "energy_kwh", "traffic_min", "created", "completed_in_shift")}
    out["worst_on_time"] = round(min(r["on_time"] for r in rows), 1)
    out["permanent"] = sum(r["permanent"] for r in rows)
    out["collisions"] = sum(r["collisions"] for r in rows)
    kinds = sorted({k for r in rows for k in r["by_kind"]})
    out["by_kind"] = {k: round(statistics.fmean(r["by_kind"].get(k, 0) for r in rows), 1) for k in kinds}
    types = sorted({t for r in rows for t in r["util_by_type"]})
    out["util_by_type"] = {t: round(statistics.fmean(r["util_by_type"].get(t, 0) for r in rows), 1) for t in types}
    return out


def meets(s: dict, target: float) -> bool:
    return s["on_time"] >= target and s["served"] >= SERVED_MIN and s["permanent"] == 0 and s["collisions"] == 0


def site_info(path: str) -> dict:
    cfg = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    from .layout import CATALOG_EXTRA
    types = {k: {"label": t.get("label", k), "count": int(t["count"]),
                 "cost_eur": t.get("cost_eur") or CATALOG_EXTRA.get(t.get("model") or k, CATALOG_EXTRA.get(k, {})).get("cost_eur"),
                 "color": t.get("color")} for k, t in cfg["robot_types"].items()}
    return {"name": cfg.get("name"), "types": types, "rates": cfg["orders"]["rate_per_hour"],
            "chargers": cfg.get("charging_bays"), "sla_s": cfg.get("sla_s", 600)}


def economics(result: dict, econ: dict | None = None, catalog_cost: dict | None = None) -> dict:
    """Cost, saving and payback for every simulated fleet of a sizing result."""
    e = copy.deepcopy(DEFAULT_ECON)
    for k, v in (econ or {}).items():
        if isinstance(v, dict) and isinstance(e.get(k), dict):
            e[k].update({kk: vv for kk, vv in v.items() if vv is not None})
        elif v is not None:
            e[k] = v
    price = dict(catalog_cost or {})
    price.update({k: float(v) for k, v in e["unit_cost"].items() if v is not None})
    hours = result["meta"]["shift_hours"]
    k = float(e["hours_per_shift"]) / hours if hours else 1.0     # simulated hours -> one real shift
    rows = []
    for c in result["candidates"]:
        s = c["summary"]
        hardware = sum(n * float(price.get(t) or 0) for t, n in c["counts"].items())
        capex = hardware * (1 + e["integration_pct"] / 100.0)
        robots = sum(c["counts"].values())
        opex = (hardware * e["maintenance_pct"] / 100.0 + robots * e["software_per_robot"]
                + s["energy_kwh"] * k * e["energy_per_kwh"] * e["shifts_per_year"])
        labour_h_shift = k * sum(n * float(e["manual_min"].get(kind, 2.0)) / 60.0 for kind, n in s["by_kind"].items())
        saving = labour_h_shift * e["labour_per_hour"] * e["shifts_per_year"]
        net = saving - opex
        payback = capex / net * 12 if net > 0 else None
        rows.append({"id": c["id"], "capex": round(capex), "hardware": round(hardware), "opex_year": round(opex),
                     "saving_year": round(saving), "net_year": round(net),
                     "payback_months": round(payback, 1) if payback is not None else None,
                     "net_total": round(net * e["years"] - capex),
                     "people_per_shift": round(labour_h_shift / float(e["hours_per_shift"]), 1),
                     "robots": robots})
    return {"assumptions": e, "prices": price, "rows": rows}


class SizingManager:
    def __init__(self, results_dir: Path, executor_factory):
        self.dir = Path(results_dir)
        self.dir.mkdir(parents=True, exist_ok=True)
        self._executor = executor_factory
        self.jobs: dict = {}
        self.lock = threading.Lock()

    def latest(self):
        p = self.dir / "sizing_latest.json"
        return json.loads(p.read_text()) if p.exists() else None

    def get(self, jid: str):
        with self.lock:
            j = self.jobs.get(jid)
            return None if j is None else dict(j)

    def start(self, path: str, target: float, load: float, hours: float, runs: int, econ: dict | None) -> str:
        jid = uuid.uuid4().hex[:8]
        job = {"id": jid, "kind": "sizing", "status": "running", "done": 0, "total": None, "step": "starting",
               "started": time.time(), "result": None, "error": None, "candidates": 0}
        with self.lock:
            self.jobs[jid] = job
        threading.Thread(target=self._run, args=(job, path, target, load, hours, runs, econ), daemon=True).start()
        return jid

    # ------------------------------------------------------------ internals
    def _batch(self, job, path, counts_list, seeds, hours, load):
        args = [(path, counts, s, hours, load) for counts in counts_list for s in seeds]
        futs = [self._executor().submit(_eval, a) for a in args]
        out = [f.result() for f in futs]
        with self.lock:
            job["done"] += len(args)
        n = len(seeds)
        return [summarize(out[i * n:(i + 1) * n]) for i in range(len(counts_list))]

    def _run(self, job, path, target, load, hours, runs, econ):
        try:
            info = site_info(path)
            seeds = list(range(1, runs + 1))
            used = [t for t, v in info["types"].items() if v["count"] > 0]
            price = {t: float(info["types"][t]["cost_eur"] or 0) for t in used}
            current = {t: info["types"][t]["count"] for t in used}
            cands, seen = [], {}
            key = lambda c: tuple(sorted(c.items()))

            def say(msg):
                with self.lock:
                    job["step"] = msg

            def evaluate(fleets, tags):
                todo = [f for f in fleets if key(f) not in seen]
                for f, summ in zip(todo, self._batch(job, path, todo, seeds, hours, load) if todo else []):
                    row = {"id": len(cands), "counts": dict(f), "summary": summ, "ok": meets(summ, target), "tags": []}
                    cands.append(row)
                    seen[key(f)] = row
                rows = [seen[key(f)] for f in fleets]
                for r, t in zip(rows, tags):
                    if t not in r["tags"]:
                        r["tags"].append(t)
                with self.lock:
                    job["candidates"] = len(cands)
                return rows

            say("simulating the current fleet")
            row = evaluate([current], ["current"])[0]
            counts, steps = dict(current), 0
            # 1) grow: one robot at a time on the busiest type until the target is met
            while not row["ok"] and steps < MAX_STEPS:
                util = row["summary"]["util_by_type"]
                grow = [t for t in used if counts[t] < MAX_PER_TYPE]
                if not grow:
                    break
                bott = max(grow, key=lambda t: util.get(t, 0))
                counts = dict(counts, **{bott: counts[bott] + 1})
                steps += 1
                say(f"adding robots - step {steps}: +1 {info['types'][bott]['label']} (busiest, {util.get(bott, 0):.0f}% busy)")
                row = evaluate([counts], [f"+1 {bott}"])[0]
            # 2) trim: try removing one robot of each type; keep the removal that saves the most money
            while row["ok"] and steps < MAX_STEPS:
                trials = [dict(counts, **{t: counts[t] - 1}) for t in used if counts[t] > 1]
                if not trials:
                    break
                steps += 1
                say(f"removing robots - step {steps}: trying {len(trials)} smaller fleets")
                rows = evaluate(trials, [f"-1 {t}" for t in used if counts[t] > 1])
                good = [r for r in rows if r["ok"]]
                if not good:
                    break
                row = max(good, key=lambda r: (sum(price[t] * (counts[t] - r["counts"][t]) for t in used), r["summary"]["on_time"]))
                counts = dict(row["counts"])
            rec = row if row["ok"] else None
            if rec:
                rec["tags"].append("recommended")
                util = rec["summary"]["util_by_type"]
                bott = max(used, key=lambda t: util.get(t, 0))
                say("headroom check: one more robot on the busiest type")
                evaluate([dict(rec["counts"], **{bott: rec["counts"][bott] + 1})], ["headroom"])
            catalog = {t: v["cost_eur"] for t, v in info["types"].items()}
            result = {"kind": "sizing", "finished": time.strftime("%Y-%m-%d %H:%M"),
                      "seconds": round(time.time() - job["started"], 1),
                      "meta": {"layout": Path(path).name, "site": info["name"], "target_on_time": target,
                               "served_min": SERVED_MIN, "load_factor": load, "shift_hours": hours, "runs": runs,
                               "sla_s": info["sla_s"], "chargers": info["chargers"],
                               "types": {t: info["types"][t] for t in used}, "rates": info["rates"]},
                      "candidates": cands, "recommended": rec["id"] if rec else None,
                      "current": seen[key(current)]["id"], "catalog_cost": catalog, "econ_in": econ or {}}
            result["economics"] = economics(result, econ, catalog)
            result["notes"] = notes(result)
            (self.dir / "sizing_latest.json").write_text(json.dumps(result, indent=1))
            with self.lock:
                job.update(result=result, status="done", step="done")
        except Exception as ex:                                       # surface to the UI instead of hanging
            with self.lock:
                job.update(status="error", error=f"{type(ex).__name__}: {ex}")


def notes(r: dict) -> list:
    """Plain-language findings for the page and the report."""
    out, m = [], r["meta"]
    C = {c["id"]: c for c in r["candidates"]}
    cur = C[r["current"]]
    E = {e["id"]: e for e in r["economics"]["rows"]}
    lab = lambda t: m["types"][t]["label"]
    if r["recommended"] is None:
        out.append(f"No fleet up to {MAX_PER_TYPE} robots per type meets the target. The layout itself is the limit "
                   "(traffic, chargers or station capacity): check the time lost to traffic and the Problems list.")
        return out
    rec = C[r["recommended"]]
    diff = {t: rec["counts"][t] - cur["counts"].get(t, 0) for t in rec["counts"]}
    if all(v == 0 for v in diff.values()):
        out.append("The current fleet is already the smallest one that meets the target.")
    else:
        more = [f"{v} more {lab(t)}" for t, v in diff.items() if v > 0]
        less = [f"{-v} fewer {lab(t)}" for t, v in diff.items() if v < 0]
        out.append("Compared with the current fleet: " + ", ".join(more + less) + ".")
    if not cur["ok"]:
        s = cur["summary"]
        out.append(f"The current fleet misses the target at this volume: {s['on_time']}% on time, {s['served']}% served.")
    er = E[rec["id"]]
    if er["payback_months"] is not None:
        out.append(f"Payback of the recommended fleet: {er['payback_months']} months "
                   f"({r['economics']['assumptions']['currency']}{er['capex']:,} invested).")
    ch = m.get("chargers")
    if ch and sum(rec["counts"].values()) > 2.5 * ch:
        out.append(f"{sum(rec['counts'].values())} robots share {ch} charger bays: consider more chargers.")
    hd = [c for c in r["candidates"] if "headroom" in c["tags"]]
    if hd:
        a, b = rec["summary"], hd[0]["summary"]
        out.append(f"One robot more on the busiest type gives {b['on_time']}% on time (vs {a['on_time']}%) and "
                   f"{b['avg_wait']} s average wait (vs {a['avg_wait']} s) - headroom for growth or faults.")
    return out
