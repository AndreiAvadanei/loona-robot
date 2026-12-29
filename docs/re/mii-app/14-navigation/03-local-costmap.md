# 03 — Local Costmap and Obstacle Model (Verified Review)

**Evidence:** `libexploration.so` (and copies inside its task libraries), decompiled under `mii_app_re/raw/decompiled/verified/nav_exploration_costmap/functions/` (addresses `0x19d...`–`0x1a0...`; `0x13...` entries are thunks). No cloud/PGM/YAML map file was found.

## 1. Class purpose

`Costmap_2d` is an in-memory two-dimensional occupancy/distance grid used by the local navigation tasks. It is constructed in each task (`Costmap_2d(int, int, bool)` / `Costmap_2d(int, int)`), updated from ToF/vision, and consumed by A*, Dijkstra, B-spline trajectory generation, and motion checks. Its `VisualizeMap` method is a debug rendering hook; it is not a map serialization API.

## 2. Fields observed in the constructor (`VERIFIED-CODE`, `0x1a00b8.c`, `0x1a01c8.c`)

- `this+0x18`: planning range / maximum distance (`double`; set from constructor parameter 2).
- `this+0x28`: grid resolution (`int`; set from constructor parameter 1).
- `this+0x10`: derived image-space size from `Tof_dis2Img(range)`.
- `this+0x20`: `size_y` (`int`).
- `this+0x24`: `size_x` (`int`).
- `this+0x00`: pointer to the 2D cell grid (`vector<vector<CellInfo>>`; accessed as row arrays).
- `this+0x18`/`+0x1a` lists: pending obstacle-removal coordinate pairs (used by `RemoveObstacle`/`UpdateObstacles`).
- `this+0x1e`/`+0x20` lists: pending obstacle-addition coordinate pairs (used by `SetObstacle`).
- `this+0xa8`: embedded `CellPrioQueue` used for propagation.
- Additional vectors/trees at `+0x58..` and `+0xe8..` store visited/obstacle state and auxiliary cell sets; `~Costmap_2d` destroys them.

## 3. Grid sizing (`VERIFIED-CODE`, `0x19fe48.c`)

`InitMapSize()` computes:

- `d = Tof_dis2Img(*(double *)(this+0x18))`
- `size_y = (int)(range / resolution + 2.0)`
- `size_x = (int)(d / resolution + 2.0)`

The `+2` adds a border cell on each side; `GetSizeX()` returns `this+0x24`, `GetSizeY()` returns `this+0x20`. The costmap code logs an error string `Costmap : The map size and resolution need to satisfy that size_y is an even number.` (VERIFIED-STRING), so `size_y` must be even for the routing/coordinate conventions used by the task.

`InitMap()` and `InitMapNoBound()` allocate/initialize the cell grid; `InitBound()` marks the outer border (it calls `Bresenham2D` for boundary lines in the decompiled body). `InitMap`/`InitMapNoBound` are large vector-allocation routines; `IsMapSizeValid()` returns `~*(uint*)(this+0x20) & 1` (checks the low bit of `size_y`, consistent with the even-number requirement).

## 4. Coordinate conversion and ToF projection

- `Tof_dis2Img(double)` (`0x19d938.c`) converts a distance (mm) to an image/grid dimension; `tof_base::convert_dis_to_img` uses `2 * d * tan(view_angle/2)` (see `02-tof-sensor-and-perception.md`).
- `Cart2Map(vector)` (`0x19f030.c`, `0x19f770.c`) projects Cartesian points into grid cells. It iterates over points, checks whether coordinates are inside the configured `size_x`/`size_y` region, calls `Tof_dis2Img`, and invokes `rayTraceLine`/`rayTracePoint` for each projected point.
- `Cart2MapTrack(vector)` (`0x19f3d0.c`) performs the same projection with tracking-specific ray tracing (`rayTraceLineTrack`).
- `rayTracePoint(int, int, vector)` (`0x19df98.c`) snaps/projects a point and calls `Bresenham2D` between the robot center/border coordinate and the target; `rayTraceLine(int,int,vector)` (`0x19dda0.c`) uses `Bresenham2D` from a border coordinate to the endpoint; `rayTraceLineTrack` is the tracking variant.
- `Bresenham2D(Cell, Cell, vector<Cell>&)` (`0x19d950.c`) is a standard integer Bresenham line walk producing grid cells, used for ToF rays and boundary lines.
- Vision-to-grid fusion happens through `ObjectDetect` boxes (see `02-tof-sensor-and-perception.md`); the costmap itself consumes projected points/obstacle lists.

## 5. Cell contents and obstacle updates

The grid cell structure is 24 bytes per cell (`CellInfo` accessed as `0x18` stride). Observed fields include:
- a state/distance value at offset 0 (`GetDistance` returns `*(undefined4*)cell`),
- a flag byte at offset +4 (states observed in `CheckVisit` as `0x02`/`0x03`),
- extra distance/cost fields at offsets +8/+0x0c/+0x10 etc. (used by A*, Dijkstra, and the propagation at `0x1a02d8.c`).

Methods:
- `SetObstacle(int,int)` (`0x19d140.c`): if the target cell is not already occupied, it appends the cell coordinate to the pending-add list (`this+0x1e/+0x20`); does not immediately modify the grid until `UpdateObstacles`/`Update`.
- `RemoveObstacle(int,int)` (`0x19d328.c`): if the cell is occupied, appends it to the pending-remove list (`this+0x18/+0x1a`).
- `OccupyCell(int,int)` (`0x19d310.c`) calls `SetObstacle`; `ClearCell(int,int)` (`0x19d4f8.c`) calls `RemoveObstacle`.
- `UpdateObstacles()` (`0x19d508.c`): first clears cells recorded in the remove list if they are now free (`state == 0`), then iterates the add tree/list and calls `OccupyCell` for new obstacle cells, compacting the lists.
- `IsOccupied(int,int)` (`0x19d0c0.c`) and `IsOccupied(int&,int&,CellInfo&)` (`0x19d0e8.c`) compare a cell's stored coordinates/occupancy fields.
- `CheckVisit()` (`0x19d718.c`): walks the visited/pending list, skips cells whose flag is `0x02`, sets flag `0x02`, and pushes each cell into `CellPrioQueue`; a second loop processes remove/visited entries. This seeds the multi-source propagation.

## 6. Distance propagation (`Update`, `0x1a02d8.c`)

After `CheckVisit()`, `Update()` runs a priority-queue wavefront over the grid:

- Pops the lowest-priority cell from `CellPrioQueue`; if its state is `0x03` it skips/continues; otherwise it examines the 8 neighboring cells (`row-1..row+1`, `col-1..col+1`, excluding the center).
- For each neighbor inside the grid (`0 < r < size_y-1`, `0 < c < size_x-1`), it computes the squared Euclidean offset from the popped cell:
  `d2 = (r - source_r)^2 + (c - source_c)^2`.
- It ignores/updates cells with an existing lower/equal distance; for a new/better value it calls `CellPrioQueue::Push`, sets the neighbor state byte to `0x02` (via `CONCAT14(2, ...)`), stores the squared value and a `sqrt` float (`__x = (double)d2; SQRT(__x)` stored in the cell), and loops.
- The propagation also checks collision/obstacle occupancy (`IsOccupied`) while relaxing neighbors; it does not simply mark a uniform inflation radius — it computes per-cell values from the wavefront.

This is the distance field used by `AStar::GetHeuristic`/`DijkstraSearch` and motion checks; `GetDistance(x,y)` (`0x19d118.c`) returns the first cell field.

## 7. Bounds and debug methods

- `InitBound()` (`0x19e5d0.c`) fills the map boundary cells; `InitMapNoBound()` (`0x19e000.c`) initializes the grid without marking a boundary; `InitMapSize()` computes dimensions; `InitMap()` calls `InitBound` and initializes cells.
- `VisualizeMap(bool)` (`0x19d930.c`) is effectively a debug flag/hook in the decompiled body; `GetMap()` (`0x19dd10.c`) copies or exposes the grid (`vector<vector<CellInfo>>`) for consumers/visualization.
- `UpdateMap(vector)` / `UpdateMap(vector,vector)` (`0x1a0c48.c`, `0x1a0ca8.c`) call `Cart2Map` then `Update()`, so a full map update is: project sensor/vision points -> trace rays -> update obstacle lists -> propagate distance field.

## 8. Persistence and scope (IMPORTANT)

- `Costmap_2d` has no `SaveMap`/`LoadMap`/serialization methods in its 29 exported methods; its methods are grid initialization, projection, obstacle/visit updates, propagation, and debug visualization.
- The only navigation data directory referenced by the libraries is `/userdata/MII/config/slam_data/` (frames/odometry/path data); no `.pgm`, `.yaml`, or costmap file path was found in `Costmap_2d` or `libexploration.so` strings.
- Therefore the costmap should be treated as a per-task local memory grid, not a persistent whole-house occupancy map. Whether any task serializes its own grid under another name was not observed (NOT VERIFIED).
