# 04 — Grid Path Planning: A*, Dijkstra, and Path Signs (Verified Review)

**Evidence:** `libexploration.so` and its task-library copies; decompiled under `mii_app_re/raw/decompiled/verified/nav_exploration_astar/functions/` and `nav_exploration_dijkstra/functions/`. Real implementations are at `0x17...` (AStar) and `0x1a...` (Dijkstra); `0x13...` addresses are direct-call thunks.

## 1. Shared grid representation

Both planners operate on `std::vector<std::vector<CellInfo>>` grids produced by `Costmap_2d` (see `03-local-costmap.md`). Cells are 24-byte `CellInfo` entries. Both planners expose the same supporting methods:

- constructor `(int size_x, int size_y, int resolution)`
- `InitMap(vector<...>&)` — copies the grid and marks cell costs/collision values
- `GetNeighbor(Node*, vector<Node*>&)` — expands cells using a neighbor-offset table built in the constructor
- `Map2Cart(Cell)` — converts grid cell coordinates to Cartesian coordinates
- `Bresenham2D(...)` — grid line walking for path/clearance and visualization
- `SetThreshCollision(double)` — sets the collision threshold
- `GetPath(...)` — reconstructs the cell path from parent pointers
- `PathGenerate(...)` — main search
- `VisualizeMap(...)` — debug output

## 2. A* implementation (`libexploration.so`, `AStar`, 17 methods)

### Constructor and weights (`VERIFIED-CODE`, `0x171ca0.c`)

`AStar::AStar(int, int, int)` stores:

- map dimensions at `this+0x58` and `this+0x5c`; resolution at `this+0x60`
- a neighbor-offset table at `this+0x10` (allocated 0x28 bytes, initialized with packed coordinate offsets)
- weight/cost fields around `this+0x78`, `+0x80`, `+0x88`, including double constants `1.0` (`0x3ff0000000000000`) and `0.4` (`0x3fd999999999999a`)
- collision threshold at `this+0x90`, default `300.0` (`0x4072c00000000000`); `SetThreshCollision` (`0x172710.c`) writes `this+0x90`
- per-cell/parent state arrays and an `AStar::PathGenerate(...)::cmp` priority-queue comparator (symbol `std::__adjust_heap<...cmp>`).

### Heuristic (`0x172718.c`, `0x172cb0.c`)

- `AStar::GetHeuristic(Node*, Node*)`:
  - computes the difference to the goal (`dx`, `dy`),
  - reads a cell distance field value `fVar8`,
  - uses an octile-style term with `-0.58578646` (2 − √2) plus the weighted distance terms at `this+0x78`/`+0x88`,
  - returns a `float`.
- `AStar::GetHeuristicDijkstra(Node*, Node*)` (`0x172cb0.c`) returns `current_cost + sqrt(dx^2 + dy^2)`; it is the Euclidean/Dijkstra-style heuristic variant.

### Grid initialization and coordinates

- `AStar::InitMap` (`0x172118.c`) loops over `size_x`/`size_y`; cells whose value is `-9.0` or whose `resolution * value` is below the collision threshold are assigned sentinel `0xffffffff`/blocked state; other cells are initialized for search. This links the costmap's obstacle/distance values to A* traversal.
- `AStar::Map2Cart` (`0x172610.c`) converts a grid cell to Cartesian coordinates using `(size - 2 - cell_x + 0.5) * resolution` and `(cell_y - size_y * 0.5 + 0.5) * resolution` (decompiled expression).
- `AStar::Bresenham2D` (`0x172250.c`/`0x13f9e0.c`) walks a grid line with integer error terms (`iVar3 = ±2*dx`, etc.), appending cells; used for paths/clearance checks.

### Search and path extraction

- `AStar::GetNeighbor` (`0x172e68.c`) iterates the neighbor-offset table, adds offsets to the current cell, bounds-checks against `size_x`/`size_y`, and appends valid neighbor nodes.
- `AStar::PathGenerate(vector&, Cell, AstarWeight)` (`0x175d28.c`) and `PathGenerateNoObs` (`0x174af0.c`) run the priority-queue search using the `AStar` comparator; `PathGenerateTrack` (`0x176f60.c`) runs the tracking variant with an additional `size_y/2` check on the goal.
- `AStar::GetPath` (`0x172f58.c`) reconstructs the path from parent links and writes `Cell` entries.
- `AStar::ExtractPathSign` (`0x173200.c`) and `ExtractPathSignNoObs` (`0x173fe0.c`) compress/select path waypoints/signs; log strings include `dense dis:`, `aStar success`, and `interaction: plan thread: astar path generate: cellGoal.x/y`, `ExtractPathSign: interp path wrong situation`, `wrong pathList size`.
- `AStar::GetPathSign(vector<Cell>&)` returns the sign/waypoint list; `AStar::PathGenerate` returns `bool`/path depending on overload.

## 3. DijkstraSearch implementation (`libexploration.so`, 15 methods)

### Constructor / thresholds (`VERIFIED-CODE`, `0x1a1880.c`)

`DijkstraSearch::DijkstraSearch(int, int, int)` stores dimensions at `this+0x40`/`+0x44`, resolution at `this+0x48`, neighbor offsets at `this+0x10`, invalid-range lethal value at `this+0x60` = `500`, and collision threshold at `this+0x68` = `300.0` (`0x4072c00000000000`).

### Search behavior

- `DijkstraSearch::InitMap` (`0x1a1ce8.c`) initializes the grid; cells with value `-9.0` or `resolution * value < threshold` are marked blocked (`0xffffffff`), and other fields are set to infinity/zero (`0x7f800000` observed). `SetInvalidRangeLethal(double)` (`0x1a1f60.c`) writes `this+0x60` (default 500).
- `DijkstraSearch::GetHeuristic` (`0x1a1e20.c`) returns `current cost + sqrt(dx^2 + dy^2)` (Euclidean distance term).
- `DijkstraSearch::GetNeighbor` (`0x1a1f78.c`) expands the neighbor-offset table with bounds checks against `this+0x40`/`+0x44`.
- `DijkstraSearch::GetValidGoal(char)` (`0x1a2408.c`), `GetValidGoalFilter(char, double, double)` (`0x1a3300.c`), and `GetValidGoalDirectFilter(char, double, double)` (`0x1a3ab8.c`) search the grid for a reachable/valid goal cell; they build/use candidate containers and log strings such as `GetValidGoal`, `hasVGoal:`, `GetValidGoalDirectFilter go mode cellGoal.x/y`, `index_left`.
- `DijkstraSearch::GetSurviveDirection()` (`0x1a1e80.c`) scans a map row/direction and returns whether a survive direction is available (`return` compares a distance/cost against half the map dimension); used by `MotionCheck::CheckSurvive` and `motionGenerate::motionBackSurvive`.
- `DijkstraSearch::GetPath` (`0x1a47c8.c`) and `PathGenerate` (`0x1a49a0.c`, `0x1a51e8.c`) reconstruct/generate paths; `PathGenerate(float)` computes a starting node from the requested range divided by resolution (`(size - range/resolution) - 1`), validates against map bounds, and runs the priority search.
- Log strings in the library: `dijkstraSearch lethal range success`, `dijkstraSearch plan range failed/success`, `dijkstraSearch transit near/mid/far/range failed/success`, `dijkstraSearch transit plan...`.

## 4. Route semantics and output

- Both planners use a 2D cell grid and produce cell paths; `AStar::ExtractPathSign`/`GetPathSign` convert the dense cell path into a reduced `pathSignList` (logged in task libraries as `pathSignList <x,y>:`, `write pathSign list`).
- Task code then passes the path to `BSplineTraj` and `MotionCheck` (see `05-trajectory-and-control.md`).
- `GetValidGoal`/`GetValidGoalFilter`/`GetValidGoalDirectFilter` and `GetValidEdgeGoal` select goal cells rather than planning directly; `GetSurviveDirection` and `MotionCheck::CheckSurvive` support the fallback/survival path when the normal goal path is blocked or tracking is lost.
- No global map file is read/written by A* or Dijkstra; they consume the in-memory grid passed to `InitMap`.

## 5. NOT VERIFIED

- Exact numeric values of `AstarWeight` and the complete neighbor-offset table (the constructor initializes packed offsets, but the decompiled constants were not expanded to human-readable direction names in this pass).
- Exact algorithm inside `GetValidGoalFilter`/`GetValidGoalDirectFilter` (candidate scoring/iteration details) beyond their input signatures, calls, and log strings.
- Whether every task uses A* versus Dijkstra in the same way; `teleoperation::plan` instantiates both `AStar`, `DijkstraSearch`, `BSplineTraj`, `MotionCheck`, `ObjectDetect`, and `Costmap_2d`.
