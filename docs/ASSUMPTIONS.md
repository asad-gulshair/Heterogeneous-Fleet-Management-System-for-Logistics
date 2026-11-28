# Design choices and assumptions

The brief asks us to explain our choices and assumptions clearly. This page lists them in one place,
with the reason for each choice and what would change it. The figures are defaults. Every one of them can be
changed in the console or in the API.

## 1. The model of the floor

| Choice | Why | Limit / what would change it |
|---|---|---|
| A 1 m cell grid for planning, reservation and collision checks | The Task 1 engine was already proven on it (0 collisions, 0 permanent deadlocks). A robot holds one cell at a time and the next cells of its route are reserved, which is how many fleet managers do zone or segment reservation. | Shapes snap to 1 m and turn in 90° steps. Curved lanes or free angles need a finer grid or a graph planner. |
| A lane map built from the layout (nodes plus lanes) on top of the grid | People and vendor systems think in named places and lanes, not cells. The lane map gives both, and exports VDA LIF for vendor master controls. | Robots still plan on the grid. The lane map describes the network and is not a second planner. |
| Traffic rules are drawn, not inferred | One-way lanes, one-robot zones and slow zones are rules a site writes down. The traffic assistant only *suggests* them, and every suggestion can be undone. | - |
| Aisle width needed = robot width + 0.15 m on each side, rounded up to whole metres | This is the usual AMR clearance rule. A 0.9 m TL-65 needs a 2 m aisle, a 0.6 m tote AMR needs 1 m. | Set per robot type: a vendor with a larger safety field gets a larger width. |

## 2. The robots

| Choice | Value | Why |
|---|---|---|
| Speeds | Tote AMR 1.0, TL-65 0.7, pallet stacker 0.5, drone 2.0 m/s | The starting values from the Task 1 brief. |
| Prices (for sizing and payback) | Tote AMR €35k, TL-65 €65k, pallet stacker €80k, drone €20k | Typical 2025–2026 list prices for these classes. They are inputs on the Sizing page, so Tusmec can enter the real prices. |
| Faults | Random breakdowns (MTBF from the layout) | Every fleet must cope with breakdowns. Sizing and comparison runs use the same seeds, so every candidate fleet sees the same faults. |
| Batteries and charging | Drain while working, charge at the charging area, staggered so the robots do not all charge at once | From Task 1. The number of charger bays limits how many robots can charge at the same time. |

## 3. Fleet sizing (robot count, cost and payback)

**Method.** Marginal analysis by simulation:
1. Simulate the site's current fleet.
2. While the target is missed, add one robot to the busiest type.
3. While the target is met, try every fleet with one robot less and keep the one that saves the most money.
4. Recommend the cheapest fleet that still meets the target, and simulate one more robot on the busiest type to show
   the headroom it would buy.

Every candidate fleet runs the same seeds (the same orders and faults), so the only difference between them is the
fleet.

**Why this method:**
- It is how integrators size fleets with a simulator.
- It answers the question the customer actually has: "the smallest fleet that carries my peak".
- Starting from the current fleet keeps every simulated fleet near the answer, so the search takes about a minute.
  Simulating hopeless fleets of one robot each was 10× slower and gave misleading busy-time figures.

**Service target.** Averaged over the seeds, all of these must hold:

| Measure | Default | Meaning |
|---|---|---|
| On time | ≥ 95 % | Orders finished within the site's SLA (10 min by default). |
| Served | ≥ 98 % | Orders placed at least one SLA before the shift end that were finished in the shift. Orders placed in the last minutes cannot finish in any fleet, so they do not count. |
| Safety | 0 | No collision and no permanent deadlock. |

**Volume.** The default is a busy day (+15 %). You size for the peak, not the average day.

**Limits of the search:**
- The search is local. It finds the cheapest fleet near the current one and does not test every combination.
  With four robot types, a full search would mean hundreds of fleets, and the neighbourhood of a sensible current
  fleet almost always holds the answer.
- If the current fleet is very far off, the result is still a fleet that meets the target, but maybe not the
  cheapest one.

**Economics.** Simple, transparent figures that a customer can check by hand:

| Item | Default | Formula |
|---|---|---|
| Investment | - | robot hardware + 20 % installation and integration |
| Running costs per year | - | 8 % maintenance + €1,500 software per robot + energy (€0.25 per kWh) |
| Saving per year | - | the work the robots did × the minutes a person needs for the same job × €25 per hour, over 500 shifts a year (2 shifts × 250 days) |
| Real shift | 8 h | Sizing simulates shorter shifts (4 h by default) to be quick. Work and energy are scaled to 8 h shifts before the saving and the running costs are worked out. |
| Manual minutes per job | box pick 1, high-shelf pick 3, pallet move 4, inventory scan 15 | Person-minutes for the same job without robots. A person picks about 60 order lines an hour; a high-shelf pick needs a ladder or reach truck; a pallet move is one forklift trip; counting one rack row by hand takes about 15 min. |
| Payback | - | investment ÷ (saving − running costs), in months. "None" if the robots never pay back. |

This is a planning estimate from the twin, not a quote. Not included: building changes, the cost of money,
residual value, and the people still needed to supervise.

## 4. ROS 2 / Nav2 adapter

| Choice | Why |
|---|---|
| A separate `tuscore_bridge` ROS 2 node that talks HTTP to TusCore | TusCore stays installable on Windows without ROS. The bridge runs where ROS runs (Docker, WSL2, the robot's PC). The API key keeps it as safe as the WMS link. |
| Paths go out as `nav2_msgs/NavigateThroughPoses` goals with the corner points | Nav2 plans the motion between the poses with its own costmaps. TusCore decides who goes where and when. This is the same split as with the other vendor adapters. |
| The twin waits for the real robot at the end of each leg | The real robot sets the pace, so the twin never runs ahead of reality. If Nav2 reports ABORTED or CANCELED, the event is logged and the twin carries on, so a shift never hangs on one robot. |
| The Gazebo world and the Nav2 map are generated from the TusCore layout | One frame for all three: cell (x, y) is at (x + 0.5, H − y − 0.5) in the map frame. No manual calibration. |
| TurtleBot3 Waffle as the Gazebo robot | It is the Nav2 reference robot, and its configuration works out of the box on Humble. |

**What was tested where:**
- With real ROS 2 Humble (rclpy, nav2_msgs, tf2) against `fake_nav2.py`, a stand-in that serves the same
  `navigate_through_poses` action as Nav2. This checked goals, feedback, results, cancelling, TF pose, initial pose and
  the twin waiting for the robot.
- The Gazebo + Nav2 container uses the standard Humble packages and launch file (`nav2_bringup tb3_simulation_launch.py`).
  It was written to run with `docker compose --profile ros2 up --build`, but it was not run in this environment,
  because the Docker registry is not reachable from it.

## 5. What the results mean

- **Simulation, not real robots.** All KPIs come from the simulated twin with the stated assumptions. The model is
  calibrated by its inputs (speeds, dwell times, order rates, faults), not by measurements from a real site.
- **Comparisons are fair by construction.** Same seeds, same orders and same faults on both sides. Only the thing
  being compared changes.
- **Repeatable.** Every run has a seed. The same seed on the same layout gives the same result.
