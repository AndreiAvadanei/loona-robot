# 05 — Trajectory Generation, Tracking, and Robot Control (Verified Review)

**Evidence:** `libexploration.so` (and its task copies), decompiled under `mii_app_re/raw/decompiled/verified/nav_exploration_bspline/functions/` and `nav_exploration_mpc/functions/`; classes `BSplineTraj`, `MpcTrack`, `motionGenerate`, `MotionCheck`, `Motor`, `FakeControl`.

## 1. B-spline trajectory (`BSplineTraj`, 51 methods)

### Construction and setup

- `BSplineTraj::BSplineTraj(double param_1, int param_2, int param_3, int param_4)` (`0x17bd88.c`) initializes defaults and stores constructor arguments at offsets `+0x210`, `+0x214`, `+0x218`; several double defaults are set in the constructor (for example `100.0`, `400.0`, `300.0`, `30.0`, `1.0`, `0.01`, and `0x200000003` packed values). Its fields include knot/control/derivative/trajectory vectors, a time/scale value at `+0x30`/`+0x40`, and an internal map (`InitMap`).
- `Cart2Map`/`Map2Cart` (`0x17c5e0.c`, `0x17c640.c`) convert between Cartesian trajectory points and grid cells; `VisualizeMap` (`0x1806a0.c`) is debug output.
- `SetThreshCollision` (`0x17cc38.c`) stores the collision threshold; `InitMap` (`0x17c550.c`) initializes trajectory/map state.

### Parameterization and knots

The class exports:
- `ParamSelect` (`0x17e6c0.c`) which selects/uses a parameterization; `PS_Uniform` (`0x17e430.c`/`0x13dc60.c`), `PS_ChordLength` (`0x17e820.c`), `PS_Centripetal` (`0x17ecd0.c`).
- `KnotGenerate` (`0x17eac8.c`).
- `BSplineInterpInit` (`0x17c698.c`) and `BSplineInterp` (`0x1877f0.c`).
- `Rank` (`0x1809d0.c`) and `BaseFunction` (`0x17cc40.c`).

### Initial guesses and optimization

- Initial guesses: `BSplineInitialGuessSimple` (`0x17e6d8.c`), `BSplineInitialGuessTrack` (`0x18d7d0.c`), `BSplineInitialGuessKinodymic` (`0x18eb38.c`).
- Closed-form/fitting: `BSplineApproxClosedForm` (`0x187d70.c`), `BSplineApproxClosedFormVersion1` (`0x189838.c`), `BSplineApproxClosedFormVersion2` (`0x18b2c8.c`), `BSplineApproxClosedFormVersionFail` (`0x1927d0.c`).
- Optimization: `BSplineApproxInit` (`0x17c6b8.c`), `BSplineApproxOptimize` (`0x18cd30.c`), `BSplineApproxOptimizeC` (`0x17fcc0.c`). `BSplineApproxOptimize` calls `nlopt::opt::mythrow` and `nlopt_create(0x29, iVar6)` (VERIFIED-CODE, `0x18cd30.c` lines around 182; `libnlopt.so.0` is a NEEDED library).
- Cost/derivatives: `ComputeCost` (`0x1838b0.c`), `ComputeCostC` (`0x185450.c`), `GetGradient` (`0x17c718.c`), `ComputeHessian` (`0x181080.c`), `GetHessian` (`0x17c980.c`).
  - `ComputeCost` computes `sincos` of an angle field and iterates knot/control vectors; it uses the trajectory time/scale and weights (VERIFIED-CODE).
  - `ComputeHessian` fills an `Eigen::MatrixXd` and loops over control-point count/dimension (`0x181080.c`).
- Trajectory prediction: `BSplinePredict` (`0x182a48.c`), `BSplineDerivativePredict` (`0x182ec8.c`), `BSplineDDerivativePredict` (`0x1833c0.c`), `BSplineThetaPredict` (`0x17d920.c`), `BSplineThetaPredictTrack` (`0x17dab0.c`), `BSplineThetaPredictTrackForce` (`0x17ddd8.c`), `BSplineThetaDerivativePredict` (`0x17e0e0.c`).
- Checks/time: `BSplineCheck` (`0x17d550.c`), `BSplineKinodymicCheck` (`0x17efb0.c`), `BSplineRestrain` (`0x17e2e8.c`), `BSplineTime` (`0x17f990.c`), `ReallocateTime` (`0x17d440.c`).
- Output: `BSplineGenerate` (`0x190588.c`, `0x191f28.c`), `BSplineGenerateTrack` (`0x190e08.c`), `BSplineGenerateTrackForce` (`0x191688.c`), `BSpline2Control` (`0x17f688.c`), `GetControl` (`0x17cee8.c`/`0x17cf48.c`).

### Verified output conversion

`BSpline2Control` (`0x17f688.c`) loops over trajectory/control arrays and logs `vRightList_:` and `vLeftList_:`; the library string `BSpline convert trajectory to vel of wheel` and `bSplineTraj dYawCur:`/`vCur:` confirm that B-spline outputs are converted into wheel velocity and yaw-rate commands. `GetControl` reads the control vector and writes a value to its output pointer. `BSplineTime` loops over velocity/control values and logs `v_:`/`vCur_:` (VERIFIED-CODE).

## 2. MPC tracking (`MpcTrack`, 6 methods)

- Constructors `MpcTrack::MpcTrack()` (`0x16acd0.c`) and `MpcTrack::MpcTrack(double)` (`0x16ad28.c`) initialize vectors/matrices; the double constructor stores the parameter at `+0xc0`/`+0xc8`-area fields (`+0xc0` and `+0xc8` as `param_1`; `+0xd0`/`+0xd8` set to 1.0).
- `MpcUpdate` (`0x16c0a8.c`, overload with an extra double at `0x16c2b8.c`) accepts four `std::vector<double>` arguments plus double parameters and an int, stores the vectors into object fields, then calls `MpcApproxClosedForm()`.
- `MpcApproxClosedForm` (`0x16b328.c`) builds/uses Eigen matrices (`Eigen::MatrixXd` allocations, index loops), calls `Rank`, and performs a closed-form solve/update (VERIFIED-CODE).
- `Rank` (`0x16b070.c`/`0x13df20.c`) computes a matrix rank using Eigen matrices/linear algebra.
- `GetControl` (`0x16adf0.c`) copies control values from the internal trajectory/control buffers to output vectors (`(vector*)param_2` resized/assigned per step).

## 3. Motion primitives (`motionGenerate`, 14 methods)

Methods (VERIFIED-BIN): `getControl`, `linspace`, `motionBackStraight`, `motionBackSurvive`, `motionCubic`, `motionGenerate`, `motionSigmoid`, `motionStay`, `motionStraight`, `motionStraightForward`, `motionStraightSurvive`, `motionSurvive`, `sigmoid_sampling`, `~motionGenerate`.

These produce command profiles for different phases:
- direct/straight motion (`motionStraight`, `motionStraightForward`)
- backward motion (`motionBackStraight`)
- emergency/survive maneuvers (`motionBackSurvive`, `motionStraightSurvive`, `motionSurvive`)
- stationary/turn generation (`motionStay`, `motionCubic`, `motionSigmoid`, `sigmoid_sampling`).

`teleoperation::plan` calls `motionStraightForward`, `motionBackStraight`, `motionStraightSurvive`, `motionStay`, `motionGenerate::getControl` (VERIFIED-CODE call list in `0x14a010.c`).

## 4. Motion/goal validation (`MotionCheck`, 28 methods)

Methods (VERIFIED-BIN): `Cart2Map`, `Map2Cart`, `CheckGoal`, `CheckGoalVision`, `CheckGoalVisionTrack`, `CheckGoalVisionTrackDynamic`, `CheckGoalVisionTrackDynamicRoute`, `CheckObs`, `CheckObsTrack`, `CheckSurvive`, `CheckSurviveTrack`, `ComputeMotionCheckThresh`, `InitMap`, `MotionCheck`, `MotionUpdate`, `MotionUpdateGoal`, `MotionUpdateGoalVision`, `MotionUpdateGoalVisionTrack`, `MotionUpdateGoalVisionTrackDynamic`, `MotionUpdateGoalVisionTrackDynamicRoute`, `MotionUpdateSurvive`, `MotionUpdateSurviveTrack`, `MotionUpdateTrack`, `ObsUpdate`, `RobotModelState`, `TrajPredict`, `VisualizeMap`, `~MotionCheck`.

Purpose:
- `CheckGoal*` verifies whether a candidate goal/path is reachable/clear (with vision and tracking variants).
- `CheckObs*` checks obstacles along the path; `ObsUpdate` updates obstacle state.
- `CheckSurvive*`/`MotionUpdateSurvive*` handle the blocked-path recovery/survive case.
- `TrajPredict` predicts trajectory cells/state; `RobotModelState` holds robot dimensions/kinematics used by the checks.
- `ComputeMotionCheckThresh` computes collision/clearance thresholds; `InitMap` receives the costmap.

## 5. Motor and fake-control interfaces

- `Motor` (20 methods) mixes motor/IMU data and writes hardware commands: `CombineDevIMU`, `CombineDevMotor`, `Convert2Dev_ear/waist/wheel`, `CubicHermiteSpline`, `InAngleCompute`, `ReadIMU_yaw_data`, `ReadMCU_waist_data`, `ReadMCU_wheel_data`, `WriteInMCU_ear_data`, `WriteInMCU_waist_data`, `WriteInMCU_wheel_data`, `WriteInMCU_wheel_lock_data`, `WriteInMCU_yaw_data`, `WriteInX3M_int16_data`, `WriteInX3M_int32_data`, plus reverse conversions.
- `FakeControl` (65 methods) maintains the high-level controller state: `GetCurPos`, `GetCurVel`, `GetCurdYaw`, `GetKeepYaw`, `GetInTrajWheel`, `GetInTrajWaist`, `GetSendTrajWheel`, `GetTrackTrajWheel`, `GetContinuousTrajWheel`, `GetWriteInYaw*`, `GetWriteInWheel*`, `GetLastWaistControl`, and setters; it is used by task loops to emulate/coordinate wheel and waist trajectory commands.

## 6. NOT VERIFIED

- Exact units and physical meanings of every BSplineTraj constructor default/weight; full closed-form derivation and NLopt objective/constraints.
- Exact equations in `MpcApproxClosedForm`/`MpcUpdate` (the decompiled code is heavily Eigen-template-inlined; only vector/matrix/rank/control flow is verified).
- Full behavior of `BSplineKinodymicCheck`, `BSplineRestrain`, and `MotionUpdate*DynamicRoute` beyond their exported names and call sites.
