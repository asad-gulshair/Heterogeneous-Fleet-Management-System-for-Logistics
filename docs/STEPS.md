# Build log - what we built and why

## Phase 1 - The twin comes alive
1. **Config-driven map** (`config/warehouse.yaml`): size, shelves, zones, robot types. New layout = edit YAML, no code change (a task requirement).
2. **Grid** (`grid.py`): turns shelf rectangles into a set of blocked cells. Ground robots cannot enter them; the drone can fly over. Clicks on a shelf snap to the nearest free cell (BFS).
3. **A\*** (`planner.py`): 4-neighbour moves, Manhattan heuristic (admissible, so paths are shortest).
4. **Robot model** (`robots.py`): one common model (type, vendor, interface, speed, battery, state, path). Every vendor looks the same to the fleet manager; vendor differences go into adapters in Phase 3.
5. **Movement**: each tick a robot gets a distance budget `speed * dt` cells and consumes it along its path; battery drains per cell.
6. **Simulation** (`sim.py`): owns grid + robots, `time_scale` runs faster than real time (needed for 8-hour shifts and 10-run comparisons).
7. **API** (`main.py`): REST for map/robots/goto/speed, WebSocket pushes the fleet state 10x/second, FastAPI also serves the frontend.
8. **TusCore Fleet Console** (`frontend/index.html`): canvas map, KPI cards, robot/vendor/task tabs, brand colors.

## Phase 2 - The right robot for the right job
1. **Capabilities** (`warehouse.yaml`): each robot type lists what it can do (`carry_tote`, `high_pick`, `move_pallet`, `scan`). Orders ask for capabilities, never for a specific vendor - this is what makes the fleet heterogeneous but manageable as one.
2. **Task model** (`tasks.py`): an order is a set of *plans*, one per role. A plan is a list of `Action(cell, dwell, label, sync)`. Simple orders have one plan; a high-shelf pick has two (scissor lift + tote AMR).
3. **Order generator** (`orders.py`): builds the plans for the four order kinds and schedules arrivals as a Poisson process per kind (exponential gaps). A fixed random seed makes every run reproducible - required for the fair Phase 4 comparison.
4. **Hand-over** (`sync="handoff"`): the lift picks from the high shelf while the tote AMR drives to the neighbouring aisle cell; whoever arrives first waits, and the hand-over starts only when both are there. Then the tote delivers to packing.
5. **Allocation** (`allocator.py`): cost = travel time (Manhattan distance / robot speed) to the first action.
   - *Greedy*: oldest order first, nearest free capable robot. Simple baseline.
   - *Hungarian*: per capability, solves the optimal assignment of waiting orders to free robots (minimum total travel time) with `scipy.optimize.linear_sum_assignment`. An aging term (0.5 s of cost per second waited) stops far-away orders from starving. A multi-role order is dispatched only when every role can be filled.
6. **Robot state machine** (`sim.py`): idle -> moving -> working (dwell) -> next action ... -> idle. `waiting` is used at hand-overs. Robots below 30 % battery stop taking orders and go to a free charger bay until 90 %. (Smart charge scheduling comes in Phase 3.)
7. **KPIs**: orders completed, orders/hour, average wait (created -> started), average cycle, utilization (busy time / total time), energy (battery % x pack kWh), stock mismatches found by the drone.
8. **API** (`/docs` shows it live): `POST /api/orders`, `GET /api/fleet`, `GET /api/orders`, `GET /api/kpis`, `POST /api/sim/allocator`, `/api/sim/speed`, `/api/sim/auto-orders`, `/api/sim/reset`.
9. **Headless run** (`scripts/run_shift.py`): simulates a whole 8-hour shift in ~10 s so we can compare strategies without waiting.

### Measured result (seed 42, default load, 8 h shift, 2435 orders - all completed)
| | Greedy | Hungarian |
|---|---|---|
| Avg wait | 156 s | 138 s (-12 %) |
| Avg cycle | 234 s | 215 s (-8 %) |
| Energy | 49.4 kWh | 48.8 kWh |

At light load (utilization ~34 %) both are identical because a free robot is always nearby - the allocator only matters when robots are scarce. The pallet stackers (2 robots) are the bottleneck at higher loads.

## Phase 3 - Sharing the floor safely
Note: the Phase 2 numbers above were measured *before* traffic control, faults and charging staggering were added; they are the idealised baseline.

1. **Cell reservation** (`traffic.py`, `sim._move`): a ground robot owns the cell it stands on and must *claim* the next cell before leaving. Two robots can therefore never share a cell - collisions are impossible by construction, and a collision counter verifies it every step (always 0).
2. **Lane discipline** (`planner.py`): A* charges slightly more for the "wrong" lane (east on even rows, west on odd rows, ...), so opposing traffic naturally uses different lanes. Deadlocks dropped from ~1300 to ~150 per shift.
3. **Priority** (`robots.priority`): processing order and who yields. Pallet stacker 3 > scissor lift 2 > tote 1 -> pallets first in narrow aisles.
4. **Deadlock handling** (`sim._resolve_traffic`): build the wait-for graph (robot -> robot whose cell it needs, or whose hand-over it waits for). A cycle = deadlock. Resolution ladder: (a) the robot that holds a contested cell and has the lowest priority detours or side-steps; (b) idle robots standing in someone's way are told to make way (evade); (c) robots blocked by a standing robot re-plan around it; (d) if the same deadlock lasts 10 s, the newest order is preempted and re-queued; (e) watchdog after 300 s (never triggered in stress tests).
5. **Order site reservation**: an order only starts if none of its work cells (pick, hand-over, drop) is reserved by another active order. This removed the "two high picks on the same bay" deadlock at its root.
6. **Faults** (`inject_fault`, `_requeue`): random (Poisson, MTBF 6 h per robot) or injected from the console. The robot stops where it is (and blocks its cell), its order - and the partner robot - are released and the order returns to the queue front; the robot is repaired after 120 s.
7. **Staggered charging** (`_charge_decision`): critical (<12 %) charges at once; <30 % charges if at most half of that robot type is already charging; <50 % tops up only when nothing is waiting for that robot's skills. Limited charger bays.
8. **Vendor adapters** (`adapters/`): the manager speaks one common language; each vendor adapter encodes it into the vendor's wire format and decodes the robot's replies - VDA 5050 over MQTT topics (`uagv/v2/.../order|state`), REST/JSON missions, CRC-framed TCP/JSON, MAVLink-style mission items. All traffic is logged to the Protocol tab. Adding a vendor = one subclass + one line in the registry + `adapter:` in the YAML. Outage toggle: no new missions to that vendor while offline.
9. **Event log + safety strip**: collisions, deadlocks auto-resolved, permanent deadlocks, faults/reassignments, time lost to traffic.
10. **Tests** (`backend/tests`): A*, adapter round-trips for all four protocols, deadlock detection, a 1-hour safe shift, fault recovery. Run `python -m pytest -q`.

### Verified (headless 8-hour shifts, high load 190 box + 50 high picks/h, ~15 random faults per shift)
12 runs (6 seeds x greedy/Hungarian): every order completed, **0 collisions, 0 permanent deadlocks**.
Honest finding: with real traffic, the allocator (greedy vs Hungarian) changes average wait only a few percent - the bottleneck is robot count and congestion, not assignment. The headline for clients is the Phase 4 comparison of separate vendor managers vs one TusCore.

## Phase 4 - Dashboard, comparison and handover
1. **Scenario A - separate vendor managers** (`sim.mode = "separate"`). Modelled, not assumed: each vendor's manager only sees its own robots, so
   - a deadlock between two vendors' robots is invisible to both managers -> it lasts until an operator clears it (`operator_response_s`, 90 s);
   - another vendor's idle robot standing in the way cannot be asked to move -> operator moves it after the same delay;
   - a high-shelf pick becomes two separate jobs: the lift's manager reports "done", the WMS notices and creates the tote job `wms_handoff_delay_s` (20 s) later - no synchronized hand-over;
   - each vendor has dedicated chargers (`chargers_per_vendor`).
   Everything else (A*, cell reservation inside one vendor's fleet, allocation algorithm, the orders, the faults) is identical, so the comparison isolates the effect of *coordination*.
2. **Fair experiments** (`experiments.py`): both scenarios use the same seeds -> identical orders and identical fault times. Runs execute in parallel worker processes (never touching the live twin). Results are saved in `results/` and shown on the Compare page with mean ± standard deviation.
3. **Result** (busy day x1.15, 10 x 8 h each): cycle time -22 %, wait -16 %, time lost to traffic -79 %, operator interventions 46 -> 0, zero collisions in both. Normal day: cycle -14 %, traffic -78 %. Peak x1.3: both setups saturate (waits ~18 min) - TusCore still completes +1.7 % more orders and is 18 % faster per order. Large layout (19 robots, 3 runs): cycle -11 %, traffic -72 %, wait +9 % (small sample) - reported as measured.
   Honest reading: throughput is equal whenever demand is below fleet capacity; TusCore's value is speed, smoothness and no manual intervention, and extra capacity only at saturation.
4. **What-if** (`apply_overrides`): robot counts per type, order rates / volume factor, number of chargers, layout file. Baseline and scenario run with the same seeds. The ROI card turns the KPI deltas into extra orders and robot hours per year vs the extra robot investment (all inputs editable).
5. **KPI history**: one sample per simulated minute (rolling throughput, queue, utilization per type from busy-time deltas, battery, faulted robots) -> Analytics charts.
6. **Shift report**: `/api/report` (JSON), `/api/report.csv`, and a printable branded page `report.html` (print -> PDF).
7. **Real MQTT**: `mqtt_bridge.py` publishes every VDA 5050 order/state message on its real topic (`uagv/v2/<manufacturer>/<serial>/order|state`) when `MQTT_HOST` is set. Verified against a live broker (62 messages in a short run). `docker-compose.yml` starts Eclipse Mosquitto next to TusCore.
8. **3D digital twin** (`frontend/js/twin3d.js`, Three.js, bundled locally): racks with stock, pallet area, packing stations, chargers, dock doors. Each robot type is its own animated model - the scissor lift raises its platform to the high shelf and lowers it for the hand-over, the pallet stacker lifts pallets on its forks, the tote AMR carries a bin, the drone takes off, spins its rotors and shows a scan beam over the racks. Floating vendor markers keep every robot readable from far away; red beacon = fault, amber = waiting for traffic. Orbit / top / follow / auto-orbit cameras.
9. **Console structure**: `index.html` + `css/app.css` + ES modules (`app.js` live data and panels, `plan2d.js`, `twin3d.js`, `pages.js`). The robot list updates in place (no re-render), so buttons are never replaced while being clicked.

### Suggested 3-5 minute demo video
1. (0:00) Live 3D twin at 10x - "12 robots, 4 vendors, 4 protocols, one TusCore". Orbit, then follow the scissor lift during a high-shelf pick and hand-over.
2. (0:45) Protocol tab - the same core speaking VDA 5050, REST, TCP/JSON and MAVLink-style.
3. (1:15) Inject a fault on a busy robot - beacon turns red, order is reassigned (Events tab). Simulate a vendor outage.
4. (2:00) Click the mode pill -> separate managers: watch congestion and operator interventions grow.
5. (2:40) Compare page - headline numbers. What-if: add two tote AMRs at peak volume -> ROI and payback.
6. (3:40) API page + `/docs`: "any WMS can submit orders". Close on the shift report.


## v1.1 - client readiness
1. **Navigation bug fixed**: the left menu buttons had no click handler (pages only opened via URL). Every page now opens from the menu; verified by clicking at 1366×768, 1536×864 and 1920×1080.
2. **Windows fix**: `.js` / `.css` MIME types registered explicitly (some Windows registries serve `.js` as `text/plain`, which blocks ES modules).
3. **No overlapping text**: safety strip stacks value over label, header collapses labels below 1500 px, KPI sub-lines rewritten, parked robots get small faint markers.
4. **Realistic material flow in 3D**: real shelf slots empty when picked and restock later; cartons fly into the tote bin, onto the packing table and along the conveyor; lift takes cartons from the top level and hands them to the tote; waiting pallets drawn at their real pickup cell, carried on the forks, stacked at the dock, truck departs when 6 are staged.
5. **Real-time operations**: fleet pause (emergency), aisle maintenance closure (high A* cost + orders wait), send-to-charger, live alerts, congestion heatmap (`/api/heatmap`), on-time KPI (SLA 10 min).
6. **Overview page** for clients (vendor health, live pipeline counters, alerts, proven value).
7. **Scale**: `warehouse_xl.yaml`, 40 robots. Full 8 h shifts: ~4,100-4,250 orders, 0 collisions, 0 permanent deadlocks, TusCore cycle -12 %, traffic -76 %, operator interventions 94 -> 0.
8. **3D performance**: shadow map refreshed every 5th frame, pixel ratio capped at 1.5, automatic low-quality mode (no shadows) if a machine renders < 22 fps.

### v1.2 - realistic carton handling in the 3D twin
- Tote AMR has a telescopic handling unit: the mast rises to the shelf level, two side arms reach into the rack,
  the carton is pulled straight onto the tray and lowered into the robot's bin (no flying boxes).
- The carton keeps its own colour and size from shelf slot to bin to conveyor.
- At packing the robot docks side-on at the conveyor, lifts the carton to belt height and pushes it onto the rollers.
  The carton rides into the PACK & SHIP tunnel and leaves the twin there.
- Scissor lift: carton slides straight out of the top level onto the raised platform; hand-over slides it across into the tote AMR's bin.
- Visual only: the simulation, its KPIs and all results are unchanged.

## Task 2 - Step 1, part 1: Layout Designer (engine + editor)
Plan and research: `docs/TASK2_PLAN.md`.
- **Layout file** (`tuscore.layout/1`): vendor-neutral JSON in metres - racks, walls, no-go zones, packing stations,
  docks, pallet areas, charging areas, robot counts, order rates.
- **Compiler** (`backend/app/layout.py`): turns a layout into the 1 m simulation map, in the same config format as the
  Task 1 YAML files, so allocation, traffic, comparison and what-if work on drawn layouts unchanged.
- **Problem checker**: unreachable stations, racks that cannot be picked, aisles too narrow for the tote AMR or the
  TL-65 (robot width + 0.15 m each side), stacker paths too narrow, overlaps, missing charging area, orders without a robot,
  too few chargers. Errors block a run; clicking a problem highlights the element.
- **Simulation generalised**: walls and no-go zones (block the drone too), vertical racks picked from east / west,
  any number of packing stations, docks and pallet areas, racks against a wall picked from the open side, robots spawn
  safely when they outnumber the charging area. Task 1 results are unchanged (checked on all three Task 1 sites).
- **Design store** with versions (`data/designs/<id>/v001.json` ...), examples in `config/layouts/` (Demo warehouse,
  Regional DC, L-shaped cross-dock with walls, door gap, vertical racks, a 1 m narrow-aisle block, two docks, an office).
- **API**: `/api/catalog`, `/api/designs` (list, get, versions, save), `/api/designs/check`, `/api/designs/{id}/apply`.
- **Layout page**: palette, drag to draw, move, resize, rotate (R), duplicate (Ctrl+D), delete, undo / redo, zoom / pan,
  everything snaps to 1 m and stays on the floor, properties in metres, robot counts and order rates, live problems,
  save (Ctrl+S) with version history, unsaved-changes guard and draft recovery, **Run shift** opens the live twin.
- **Twin**: 2D and 3D draw walls, no-go zones, vertical racks (picking arm works on both axes), several docks and pallet areas.
- Tests: 23 (10 new): every example runs with 0 collisions / 0 deadlocks, the redrawn Task 1 site gives the Task 1
  result exactly, every check rule, the API save / version / apply flow.

## Task 2 - Step 1, part 2: floor plan, custom robots, user guide
- **Floor plan underlay**: upload a PDF, PNG, JPG, WEBP, BMP, TIFF or GIF (button or drag-and-drop). A PDF is rendered on the
  server at 150 dpi (pypdfium2) with page choice. Files are stored by content hash in `data/backgrounds/` and saved with the layout.
- **Two-point scale**: click two points (Shift = straight), type the real distance; the plan rescales around the
  first point. Floor = plan sizes the floor (and moves the drawing with it); auto after the first scale on an empty floor.
  Move plan (drag / arrows 10 cm), turn 90°, free angle, fade, dark mode for paper plans, lock, show / hide, replace, remove.
  All of it is in undo / redo and saved in every version. The plan is only a tracing guide; the simulation never reads it.
- **Custom robot types**: name, job (tote carrier, high-shelf picker, pallet mover, flying scanner), vendor, protocol
  (VDA 5050 / REST / TCP-JSON / MAVLink), width, length, speed, battery, price, colour. Compiled as the built-in robot of that
  job with the new numbers, so allocation, traffic and the vendor adapters need no change. Checks use the widest robot of
  each job in the fleet. Robot library (`data/robots.json`, `/api/robot-types`) to reuse types; each layout keeps its own
  copy so old versions always run the same. The 3D / 2D twin draws a custom robot like the built-in robot of its job, in its colour.
- **Sample plan**: `config/plans/sample-floor-plan.pdf` (+ PNG), 80 x 50 m hall with an 80.00 m dimension line.
- **User guide**: `docs/USER_GUIDE.md`.
- Tests: 27 (4 new): custom robot compiles, runs and is checked by its width; bad values clamped; PNG / PDF upload and
  page switch; DWG rejected with advice; path traversal blocked; the plan never changes the compiled map; robot library API.

## Task 2 - Step 2, part 1: lane map and traffic rules
- **Traffic layer** in the layout (`traffic_rules:` in the compiled config): one-way lanes (E / W / N / S, crossing allowed,
  crossing lanes of both axes work), one-robot zones (intersections, doors, narrow passages), slow zones (max m/s),
  named waypoints (mission stops for part 2). Drawn, moved, rotated (the arrow turns too) and edited like other elements.
- **Planner**: a move against a one-way lane is never planned (hard rule, ground robots); slow zones cost the time they
  take, so routes avoid them when a reasonable way around exists. Detours, sidesteps and make-way moves obey lanes too.
- **Movement**: slow zones cap the speed; a robot enters a one-robot zone only when nobody is inside or driving in
  (stateless check on cell reservations, so a zone can never be left locked). Waiting counts as traffic delay and is
  reported as `zone_wait_min`; waits form wait-for edges, so the existing deadlock resolution covers zones too.
- **Reachability with lanes**: a cell counts as reachable only if a robot can drive there and back to the charging area
  (forward and backward search). Rack bays, stations and hand-over cells follow it; in a one-way aisle the hand-over
  partner waits upstream.
- **Checks**: lane into a dead end, lanes that trap a station, opposite overlapping lanes, lane on a rack / wall,
  one-robot zone over chargers or work areas, waypoint unreachable or on a rack.
- **Traffic assistant** (`POST /api/designs/suggest-traffic`, Suggest traffic button): 1 m aisles open at both ends
  become one-way lanes in alternating directions (snake), door gaps of 1-3 m become one-robot zones; a suggestion is kept
  only if it adds no error. L-shaped example: 2 lanes + 1 door zone.
- **Twin**: 2D and 3D draw lanes with arrows, one-robot zones with a yellow / black safety border, slow zones with the limit,
  waypoints as pins.
- **Fixed on the way**: when a rack's preferred face is a narrow aisle but the other face is wide, high picks now use the
  wide face (`lift_bays` with the face); before, the TL-65 could be sent into a 1 m aisle.
- Verified: L-shaped site + suggested traffic + a slow zone, seeds 1-4, both modes, 2 h: 0 collisions, 0 permanent
  deadlocks, 0 wrong-way moves, never two robots in a one-robot zone, never faster than a slow zone allows.
  Rules cost cycle time (e.g. 104.8 -> 113.5 s), which the twin now shows.
- Tests: 33 (6 new).

## Task 2 - Step 2, parts 2 and 3: missions, WMS, database, replay, login, alarms
- **Order priorities** (low / normal / high / urgent): queue order and Hungarian cost (one level = 5 min of waiting);
  default priority leaves every earlier result identical (Task 1 seed 3, 2 h: 528 orders, 128.1 s - unchanged).
- **Order lifecycle hooks** in the simulation (created / started / requeued / leg / done / cancelled) - the WMS gateway,
  missions and the recorder all listen to the same events. **Cancel** for queued and running orders (robots stop and are freed).
  Orders can be bound to a robot type or one robot (`require`), respected by both allocators.
- **Missions** (`app/missions.py`, Missions page): multi-step jobs - go, load, unload, lift, set down, scan, wait -
  to waypoints, zones, rack bays or x,y; robot by job, type or name; priority; run once, N times or until stopped,
  every N minutes; pause / resume / stop / run now / delete; re-validated when the layout changes; stored in the database.
- **WMS gateway** (`app/wms.py`, `/api/wms/*`, API page): order lines with the WMS's own ref (idempotent), types
  box_pick / high_pick / pallet_move / inventory_scan / transport, location + destination, priority; statuses
  queued / in_progress / done / cancelled / rejected with reasons and history; event feed for polling; webhooks with
  retries (background thread); API key (X-API-Key) that reaches only the WMS endpoints. Works in both modes
  (separate managers: the second leg keeps the WMS ref). High picks at a given bay use the side where the lift fits.
- **Mock WMS**: built in (waves, ABC pick profile, 10 % express / 2 % urgent, scans low priority) and stand-alone over
  HTTP (`backend/scripts/mock_wms.py`, standard library only).
- **Database** (`app/store.py`, SQLite in WAL mode, `data/tuscore.db`): users, sessions, settings, shifts, replay
  frames (1 per simulated second, zlib), events, orders, alarms, audit log, missions, WMS orders. The recorder
  (`app/recorder.py`) buffers and writes every ~2 s; replay frames are kept for the last 30 shifts.
- **History page**: recorded shifts, 2D replay with timeline, speed and play, events / alarms / orders synced to the
  timeline (click to jump).
- **Login** (`app/auth.py`): operator / admin, PBKDF2 passwords, HttpOnly session cookie (or Bearer token),
  first-start passwords must be changed, 5 wrong passwords = 60 s lock, permissions checked for every API call and
  the WebSocket, audit log of every change; Users dialog for admins. `TUSCORE_AUTH=off` for a demo without login.
- **Alarms** (`app/alarms.py`): raised / acknowledged / cleared lifecycle (cleared-but-unseen stays until acknowledged),
  levels critical / major / minor / info, one-off events (collision, deadlock), bell + drawer in the header, history.
- **Fixed on the way**: the traffic-rule section of the compiled layout used the key `traffic`, which is also the
  key of the traffic timing settings (block_s 0.5 s) - layouts with traffic rules fell back to 1.0 s. Now `traffic_rules`.
- Docs: `docs/API.md` (auth, WMS integration, statuses, missions, alarms, replay), user guide sections 8-12.
- Tests: 44 (11 new, `tests/test_step2.py`).

Next (Step 3): robot count vs cost and payback, ROS 2 / Gazebo / Nav2 adapter, installer, documentation, video, report.

## Task 2 - Step 3: robot count and payback, ROS 2 adapter, installer, documentation

**Fleet sizing** (`sizing.py`, **Sizing** page)
- *How many robots do I need?* is answered by marginal analysis with the simulator.
  1. Start from the current fleet.
  2. Add a robot to the busiest type until the target is met.
  3. Try every fleet with one robot less while the target holds, and keep the cheapest.
- Same seeds for every candidate fleet: the same orders and the same faults.
- A fleet must meet all of these:
  - on time ≥ target;
  - served ≥ 98 % (a new `served_pct` KPI ignores orders placed in the last SLA window, which no fleet can
    finish in time);
  - 0 collisions;
  - 0 permanent deadlocks.
- The economics scale the simulated shift (4 h by default, for speed) to 8 h real shifts.
- The cost and payback model is a pure function, so the customer can change prices and labour figures without
  running the simulation again.
- First version, rejected: it started from one robot of each type. That took 4.5 min and gave misleading
  utilisation figures in overloaded fleets. Starting from the current fleet takes 30–50 s.
- Demo warehouse at a busy day (4 h × 3 seeds): 8 fleets simulated.
  - Recommended: 6 Tote AMR, 2 TL-65, 2 stackers and 1 drone, which is one TL-65 fewer than today.
  - On time: 99.9 %. Investment: €624k. Payback: 8.3 months (they do the work of about 9.6 people per shift).
  - One more tote AMR cuts the average wait from 129 s to 28 s.

**ROS 2 / Nav2 adapter** (`adapters/ros2.py`, `ros2/`)
- `Ros2Nav2Adapter` turns the corner points of a route into `NavigateThroughPoses` goals in the map frame.
- `tuscore_bridge` (rclpy) sends the goals to Nav2 and reports the real pose and goal status back over HTTP.
- The twin waits at the end of each leg until Nav2 succeeds. If Nav2 aborts or cancels, the event is logged and
  the twin carries on.
- A robot can be linked while the shift runs: the bridge's first call links it.
- The Gazebo world (merged boxes) and the Nav2 map (PGM at 5 cm) are generated from the layout.
- Docker: ROS 2 Humble with Gazebo, Nav2 and TurtleBot3 (`docker compose --profile ros2 up --build`).
- Tested with real ROS 2 Humble against `fake_nav2.py`, which serves the same action as Nav2:
  - goals, feedback, cancel when a goal is replaced, initial pose, TF pose;
  - the twin holding while the robot drives;
  - `start.sh` end to end in FAKE mode.
- The Gazebo container itself was not run here, because the Docker registry is not reachable from the build
  environment.

**Lane map** (`lanemap.py`)
- Nodes: aisle ends, stations, docks, pallet areas, charging areas and waypoints.
- Lanes are planned between nearby nodes. A lane is one-way when driving it backwards would break a drawn rule.
- Shown by the **Lanes** button on the 2D twin.
- Exported in VDA LIF shape at `GET /api/lanemap?format=lif`.

**Layout assistant** (`assistant.py`)
- Three options for a floor size: storage first, cross-aisle, and short-travel U-flow.
- Every option is checked and simulated for one hour.
- **Open in designer** loads it for editing.

**Unusual layouts**
- New tests cover a 70 m single corridor, rooms joined by doors, vertical racks between no-go zones, a 16 × 12 m
  site and a 150 × 100 m site with few robots. Each runs in both modes.
- They found a real livelock: two scissor lifts in a 2 m aisle kept handing the same preempted order back and
  forth.
  - Fix: a preempted order now waits 20 s (up to 80 s if it is preempted again) before it can be dispatched again.
  - The Task 1 result is unchanged.

**Installation and documentation**
- `install.bat` sets up the Python environment and adds the desktop and Start-menu shortcuts.
- `start.bat` and `stop.bat` start and stop the server. `uninstall.bat` removes the shortcuts.
- `scripts/make_release.py` builds `dist/TusCore-2.0-windows.zip`.
- New: `docs/ASSUMPTIONS.md` (every choice and default) and `docs/ROS2.md`.
- Updated: the user guide (sections 13–17) and the API docs (sections 6–9).
- 62 tests pass.
