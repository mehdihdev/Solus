# SOLUSDEV-330 P9 live proof: the Simulation node and tests

- Date: 2026-11-25.
- Commit: `e82e1805` (branch `SOLUSDEV-330-live-bench`), with other agents' uncommitted desktop edits in the working tree (the renderer reloaded itself several times during the run).
- Environment: Ubuntu 24.04.5 LTS, aarch64, NVIDIA GB10. The API on 127.0.0.1:8327 runs on the database copy `solus_bench` with scripted model adapters (the scratchpad launcher). The renderer runs on http://localhost:5183 in a browser driven by the Playwright MCP tools, signed in as member A, project `new_demo`.
- Scope of this run: the facts of plan step 7's first check, item 7.1 (the panel as it reads now) and item 7.6 (the refusals over REST). The tester started no companion, no API and no bench session, and did not restart anything shared.

## 1. Facts (read-only)

1. **No Solus companion process runs on this machine.** The process list has no `solus_companion` process, for this user or any other. The product agrees: `GET /projects/{P}/bridge` answers `connected: false`, `companion_version: null`, `servers: []`, and the read route answers `companion: "not_connected"`.
2. **A companion can be started from this worktree in a documented dev mode.** The mode is `python -m solus_companion` (docs/qa/COWORK_QA_local-bridge.md, "Required setup"). It is configured by environment:
   - `SOLUS_COMPANION_URL` must be `ws://127.0.0.1:8327/api/v1/projects/<project>/bridge`. Plain `ws://` is allowed for localhost only, and only allowlisted hosts are dialled (localhost and 127.0.0.1 by default).
   - `SOLUS_COMPANION_TOKEN` takes member A's access token.
   - `SOLUS_COMPANION_INTEGRATIONS_ROOT` takes this repo's `integrations/mcp`.
   - `SOLUS_COMPANION_INSTANCE_FILE` points at its own file, so that `~/.solus/companion_id` is not used.
   - `SOLUS_COMPANION_WORKSPACE` takes the linked working folder. The Gazebo fork's `bin/launch` exits 78 without it.
   - `SOLUS_COMPANION_MCP_ENVS_ROOT` is the documented per-worktree override for the forks' environments (docs/architecture/mcp-fork-runtime.md section 2).
   - `solus_companion` 0.1.0 imports from this worktree's `.venv`.
3. **The Gazebo fork cannot launch yet on this machine.** It has a `requirements.lock.txt`, so the companion launches it only from a trusted, stamped environment under the envs root. Otherwise it reports `needs_setup:no_env` (SOLUSDEV-329). No such environment exists: `~/.local/share/solus/mcp-envs` and `~/.solus/mcp-envs` are both absent. Building one is `solus-companion runtime provision --fork gazebo --envs-root <dir>`, a hash-locked binary-only pip install from pypi.org (network). The base interpreter would be `/usr/bin/python3` 3.12.3. That step installs software, so this run did not do it.
4. **`gz`.** `/opt/ros/jazzy/opt/gz_tools_vendor/bin/gz` exists. `gz sim --versions` prints `8.15.0` (Harmonic), with the ROS Jazzy environment sourced.
5. **A headless server runs here without root.** The test was `gz sim -s -r -v 2 empty.sdf`, run as this user's own process from a scratch copy of the stock `empty.sdf`, with `GZ_PARTITION=solus-p9live-check`, `GZ_IP=127.0.0.1` and HOME set to the scratch directory. It was alive after 5 s, and `gz service -l` listed 45 services, including `/world/empty/control`. It was stopped with SIGTERM to its own process group (by its pid) and exited 0. No `gz sim` process is left. The server-only empty world needed no GPU; the GPU is present (NVIDIA GB10) but was not exercised.
6. **The values the two Gazebo settings would need** (as in docs/qa/COWORK_QA_sim-integrations.md and the SOLUSDEV-322 completion report):
   - `SOLUS_GAZEBO_PATH=/opt/ros/jazzy/opt/gz_tools_vendor/bin`
   - `SOLUS_SIM_ROOTS=/opt/ros/jazzy/opt/gz_sim_vendor/share/gz/gz-sim8/worlds`, optionally followed by `:<a scratch folder of worlds>`.
   - With them, the simulator's own variables from `source /opt/ros/jazzy/setup.bash` (`GZ_CONFIG_PATH`, `GZ_SIM_SYSTEM_PLUGIN_PATH`, `GZ_SIM_RESOURCE_PATH`, `LD_LIBRARY_PATH`).
   - The same `GZ_PARTITION` and `GZ_IP=127.0.0.1` for both the companion and the API. This host is multi-homed (Wi-Fi, tailscale, docker bridges), and P8's live smoke found that local service calls time out unless `GZ_IP` is pinned.
   - Both settings belong to the companion's environment. `SOLUS_GAZEBO_PATH`, together with the `GZ_*` variables, is also needed in the API's environment, so that the bench session's Gazebo source can stream `joint_state` (gazebo-integration.md, "Environment values").
7. **The running API does not have them.** Its launcher (`scratchpad/bench_api/launcher.py`, read, not edited) sets the database, Redis, CORS, the artifact, bench and replay roots and the credit allowlist. It sets neither Gazebo setting and no `GZ_*` variable. The process environment cannot be read (`/proc/<pid>/environ`: permission denied). The tester's own shell has none of them set either.
8. **The transport partition (the risk of 6.D9) cannot be checked now:** no companion runs, and the API has no `GZ_*` value. It must be set the same on both sides, as in item 6.
9. **The database copy holds no `simulation_model` row.** This was checked through the product's read route, not SQL: `GET /projects/{P}/bench/simulation` answers `scenes: []`, `scenes_more: 0`. `.solus` › Tests is empty (`GET /projects/{P}/solus`: `"tests": []`).

## 2. The proof's items

### 7.1 The panel: seen live

On the Workspace, the Simulation node was selected as the member signed in as A. The panel reads:

> Simulation
> Scenes and tests for this project
> Simulators · PER USER
> MuJoCo · on this Solus
> Gazebo 8.15.0 · this computer
> Isaac Sim — Isaac Sim ships for x86_64 only.
> Connect the Solus companion on this computer to see your simulators.
> Scenes in your sim folders · 0
> Scenes are files in your sim folders. They follow those files.
> Simulation models · 0
> No simulation model yet. A robot gets one when SOL makes it.
> Tests · 0
> No test yet. Ask SOL to save one.
> Run on Live Bench [Run on Live Bench]
> SOL works inside the simulator. Solus has no simulator screen of its own.

Screenshot: `/tmp/claude-1000/-home-beeboss-Solus-livebench/30acce26-f8bf-49f7-b484-59adef21c66c/scratchpad/bench_ui/final/itemP9_panel.png`.

The panel matches the read route's answer:

- `runner: true` and `companion: "not_connected"`.
- `mujoco`: on this Solus, installed 3.11.0, not runnable ("No job queue is configured on this server to run rung-3 jobs.").
- `gazebo`: not on this Solus, installed 8.15.0, not connected ("The companion is offline (bridge offline).").
- `isaac`: x86_64 only.
- No files, `roots: null`, no scenes and `owned_world: null`.

The panel shows no file or scene rows because none exist. B's view was not shown, because only member A's token was used in this run.

### 7.2 A scene: not shown

The copy holds no `simulation_model`, and no companion is connected, so no world can be opened. Per the plan, the scene `[Run]` is then proven by P9-07 and P9-13 only. The `[Run on Live Bench]` path needs the companion with its Gazebo fork (section 3).

### 7.3 Mapping: not shown

There is no world and no spawned model to map; this needs the companion (section 3).

### 7.4 Save a test: not shown

This needs a scripted `bench.save_test` turn and its card. It was out of this run's scope, and the run's test needs a world to be meaningful (section 3).

### 7.5 Run it: not shown

There is no test and no companion; the scripted `gazebo.run_routine` needs a connected Gazebo fork (section 3).

### 7.6 The refusals by hand: seen live (in part)

These were made as member A over REST against `/api/v1/projects/{P}`. `/healthz` answered `200 {"data":{"status":"ok"}}` after each one.

| Request                                                                                                           | Status | Body                                                                                                                |
| ----------------------------------------------------------------------------------------------------------------- | ------ | ------------------------------------------------------------------------------------------------------------------- |
| `POST /sol/conversations/{C}/messages` `{"scene": <random uuid>, "surface": "bench", "force_confirmation": true}` | 422    | `validation_error`, `That scene is not available.`                                                                  |
| the same with `scene` = a part's id (servo 3)                                                                     | 422    | `validation_error`, `That scene is not available.`                                                                  |
| the same, `scene` with no `surface`                                                                               | 422    | `validation_error`, detail `Value error, a scene is picked on the bench surface only` (input shown as `<redacted>`) |
| the same with `surface: "workspace"`                                                                              | 422    | `validation_error`, detail `Input should be 'bench'` at `body.surface`                                              |
| `POST /solus/tests/entries` `{"kind": "text", "text": "a typed test"}`                                            | 422    | `validation_error`, `Tests are saved by SOL with bench.save_test. Edit or delete one here once it exists.`          |

No turn was stored by the four scene refusals: the conversation's newest turn (`GET .../turns`) predates them.

Not shown:

- a scene id of another team's model (no simulation model exists in any team reachable here);
- the PATCH with `rule_ids: ["sol_look"]` (no test row exists to patch);
- `bench.run_test{where: "hardware"}` through a scripted turn (out of this run's scope).

Model calls: `calls.jsonl` had 94 lines before the refusals and 94 after the whole run, so the run made 0 model calls.

### 7.7 Honesty check: seen live for this run

`lsof /dev/ttyUSB0` printed no holder, both at the start of the Gazebo check and at the end of the run; the port was never opened. The only Gazebo process this run started was the 5-second check server, stopped by its own pid. The proof's own `gazebo.stop` path was not reached, because no world was opened through the product.

### 7.8 The spec's "cannot be proven here" list: cannot be proven here

- a test on hardware (blocked);
- Isaac (not installed; Isaac Sim ships for x86_64 only, and this host is aarch64);
- looks during a sim test, and decision 6's "every 5 s while a test runs", with its acceptance line "layer 3 at the default cadence during a test, within the cap" (P7's scheduler answers False for sim sessions; P7's tests prove the cadence, and P9's tests prove only that the seam is armed and disarmed);
- a hosted API's panel (proven by tests);
- two members' tests at the same time (one owned world per project);
- real model wording (scripted, counted).

Added by this run: 7.2 to 7.5 cannot be shown on this machine as it stands. The companion is not connected, the Gazebo fork has no trusted environment, the API has no Gazebo settings, and the copy has no simulation model. This is the same state as P11 part B's item F3.

## 3. What must be set or started for the rest

The orchestrator or the person must do the following. Nothing here was done by this run.

1. **Build the Gazebo fork's environment** (network install from pypi.org, hash-locked). Use a dev envs root owned by this user, for example `<scratch>/mcp-envs`:
   `SOLUS_COMPANION_INTEGRATIONS_ROOT=/home/beeboss/Solus-livebench/integrations/mcp uv run --no-sync python -m solus_companion runtime provision --fork gazebo --envs-root <scratch>/mcp-envs --python /usr/bin/python3`
   Run it from `packages/companion`, or with the worktree's `.venv` python.
2. **Restart the API on 8327** with the launcher's variables plus the following. Set them only after the person has given or confirmed them; `.env*` was not read.
   - `SOLUS_GAZEBO_PATH=/opt/ros/jazzy/opt/gz_tools_vendor/bin`
   - `SOLUS_SIM_ROOTS=/opt/ros/jazzy/opt/gz_sim_vendor/share/gz/gz-sim8/worlds`
   - `GZ_PARTITION=solus-p9live`
   - `GZ_IP=127.0.0.1`
   - the Harmonic variables from `source /opt/ros/jazzy/setup.bash`: `GZ_CONFIG_PATH`, `GZ_SIM_SYSTEM_PLUGIN_PATH`, `GZ_SIM_RESOURCE_PATH`, `LD_LIBRARY_PATH`
   - `PYTHONPATH` stays cleared.
3. **Start a dev companion** as an own process, with its own `HOME` under the scratchpad and the same Gazebo variables:
   - `SOLUS_COMPANION_URL=ws://127.0.0.1:8327/api/v1/projects/01a15663-365e-75cd-b8f3-01a8c520a859/bridge`
   - `SOLUS_COMPANION_TOKEN=<member A's token, from the token file, never printed>`
   - `SOLUS_COMPANION_INTEGRATIONS_ROOT=/home/beeboss/Solus-livebench/integrations/mcp`
   - `SOLUS_COMPANION_MCP_ENVS_ROOT=<scratch>/mcp-envs`
   - `SOLUS_COMPANION_INSTANCE_FILE=<scratch>/home/.solus/companion_id`
   - `SOLUS_COMPANION_WORKSPACE=<a scratch working folder>`
   - `SOLUS_GAZEBO_PATH`, `SOLUS_SIM_ROOTS`, `GZ_PARTITION=solus-p9live`, `GZ_IP=127.0.0.1` and the Harmonic variables, as in step 2.
   - The command: `uv run --no-sync python -m solus_companion`, with stdin not a TTY or the token given as above.
   - Check: `GET /projects/{P}/bridge` shows `connected: true` with `gazebo` ready, and the read route answers `companion: "connected"` with files listed.
   - It must be stopped by its own pid at the end.
4. **Member B's token**, for B's view of 7.1 and B's edit in 7.4.
5. **For a scene `[Run]` (7.2)**: a `simulation_model` on the copy, made by SOL (`sim.*` model tools). Otherwise 7.2 stays "proven by P9-07 and P9-13" and the proof goes through `[Run on Live Bench]`.
6. **Scripted rounds** staged in `bench_api/rounds/` for the world, the map, `bench.save_test`, `bench.run_test` and `gazebo.stop`, as in plan step 7.2 to 7.5.

---

# Part 2 (2026-11-25, afternoon): the proof with the companion and Gazebo

- Commit: `6de58856` (branch `SOLUSDEV-330-live-bench`), working tree clean at the start.
- The API on 127.0.0.1:8327 had been restarted by the orchestrator through the scratchpad's `launch_gz.sh`, with `SOLUS_GAZEBO_PATH=/opt/ros/jazzy/opt/gz_tools_vendor/bin`, `SOLUS_SIM_ROOTS=/opt/ros/jazzy/opt/gz_sim_vendor/share/gz/gz-sim8/worlds`, `GZ_PARTITION=solus-p9live`, `GZ_IP=127.0.0.1` and the ROS Jazzy (Gazebo Harmonic) variables, `PYTHONPATH` cleared, scripted model adapters only. The tester did not stop or restart it.
- Scripted models only: every model call is one line of the scratchpad's `bench_api/calls.jsonl`; real model calls 0. Member A only (no second token), so every "as B" step is skipped.
- Screenshots: `/tmp/claude-1000/-home-beeboss-Solus-livebench/30acce26-f8bf-49f7-b484-59adef21c66c/scratchpad/bench_ui/final/itemP9_*.png`.

## What the tester set up (own processes, scratch folder `scratchpad/p9live/`)

1. **The Gazebo fork's environment**, with the product's own command from the repo root: `solus_companion runtime provision --fork gazebo --envs-root <scratch>/mcp-envs --python /usr/bin/python3`. It answered `venv`, `check 1/1`, `install 31/31`, `stamp 1/1`, then `fork_result ... outcome: ok` and `done ... ok: 1, failed: 0`. It asked for nothing else (no other index, no sudo, no system package).
2. **One dev companion** (`python -m solus_companion`, `PYTHONPATH` unset), from a wrapper script that sources `/opt/ros/jazzy/setup.bash` and sets its own `HOME` under the scratch folder, `SOLUS_COMPANION_URL` (the project's bridge on 127.0.0.1:8327), the token read from the token file into the environment (never printed), `SOLUS_COMPANION_INTEGRATIONS_ROOT`, `SOLUS_COMPANION_MCP_ENVS_ROOT`, `SOLUS_COMPANION_INSTANCE_FILE`, `SOLUS_COMPANION_WORKSPACE`, the two Gazebo settings, `GZ_PARTITION=solus-p9live` and `GZ_IP=127.0.0.1`.
   - `GET /bridge` answered `connected: true`, `companion_version: "0.1.0"`, `gazebo` `ready`, `machine` `ready`; the other forks `not_launched` (`needs_setup:no_env`, or not available on Linux).
   - With stdin from `/dev/null` its log shows one asyncio `PermissionError` from the stdin token loop's reader. It is not fatal: the bridge connected and stayed connected.
3. **A scratch world.** None of the 125 stock worlds can carry this proof. The parts' joints must be named after the arm's parts for `sim.map_to_parts` to match them, and a model needs a joint-state publisher and position controllers. So the tester wrote `p9live/worlds/p9_arm.sdf`: world `p9_arm`, model `fake_arm`, three revolute joints with a `JointStatePublisher` and one `JointPositionController` per joint on the default `cmd_pos` topics. It passed `gz sdf -k`. The tester then restarted the companion (by its own process group) with `SOLUS_SIM_ROOTS` set to the stock folder followed by `:<scratch>/worlds`, as section 1 item 6 allows. The API's own `SOLUS_SIM_ROOTS` was not changed. The world went through three versions during the run (defects 1, 2 and 4 below say why):
   - joints `servo1`..`servo3` with the publisher at its default rate;
   - the same with `<update_rate>20</update_rate>`;
   - joints renamed `servo_1_joint_1`, `servo_2_joint_2`, `servo_3_joint_3`. This is the version used for 7.3 to 7.5.

Model calls before any step: `calls.jsonl` had 94 lines. Provisioning, the companion and the reads below added none.

## 7.1 The panel, with the companion connected: seen live

`GET /bench/simulation` answered:

- `companion: "connected"`, `runner: true`;
- `gazebo`: `connected: true`, `runnable: true`, `version: "8.15.0"`, `reason: null`;
- `mujoco` and `isaac` as in part 1;
- `files`: 125 Gazebo files with the stock root (`roots: 1`), then 126 with the scratch root (`roots: 2`, `p9_arm.sdf` last); `files_more: 0`, `files_dropped: 0`;
- `scenes: []` and `owned_world: null`.

The API log line: `simulation read ... companion=connected scenes=0 files=126 more=0 dropped=0`.

The panel (Workspace › Simulation) reads `Simulators PER USER / MuJoCo · on this Solus / Gazebo 8.15.0 · this computer / Isaac Sim — Isaac Sim ships for x86_64 only. / Connected once for you. There is nothing to set up per project.` It then shows `Scenes in your sim folders · 126` with every file and the word `Gazebo` (`3K_SHAPES.SDF` … `P9_ARM.SDF`), and `SOL can open one of these when you press Run on Live Bench.` Below that come `Simulation models · 0`, `Tests · 0` and `Run on Live Bench`. Screenshot: `itemP9_panel_connected.png`. The top bar reads `Bridge attention`, since most forks are not launched. B's view: skipped (no second token).

## 7.2 A scene: seen live (`[Run on Live Bench]`), the scene `[Run]` not shown

The copy holds no `simulation_model` (`scenes: []`), so the panel has no scene row. SOL's tools that make one (the `sim.*` model tools) need a CAD twin and generated model artifacts that this copy does not hold, so no model was made. The scene `[Run]` is therefore proven by P9-07 and P9-13 only, and the live proof went through `[Run on Live Bench]`.

`[Run on Live Bench]` switched to the bench and sent the typed turn `Run a scene on Live Bench.` Two rounds were staged for it:

1. `gazebo.open_world {world_ref: "p9_arm.sdf"}` answered `ok`: `owner: "sol"`, `world: "p9_arm"`, `distro: "Harmonic"`, `family: "gz"`, `version: "8.15.0"`, `family_reason: "hinted by the world file (gz)"`, with a session id. No card was shown: the owned world's hook answers no card.
2. `bench.start_session {source: {provider: "gazebo", options: {world: "p9_arm", model: "fake_arm"}}}` answered `ok`: subject `scene` `Gazebo p9_arm/fake_arm`, `parts: []`, `attached: false`.

The companion started `gz sim -s -r <scratch>/worlds/p9_arm.sdf`, and the API started its own `gz-transport-topic -e -t /world/p9_arm/model/fake_arm/joint_state --json-output`. Both ran on the shared partition: the API's stream received what the companion's server published.

The bench showed `Gazebo p9_arm/fake_arm / Connected · no data yet` and one window, `Data check` (`Nothing has arrived yet, so nothing can be checked.`). The joints rest at exactly 0 rad, and nothing streams then (defect 1). A scripted `gazebo.set_joint_targets` (owned world, no card) moved them to 0.3, 0.2 and -0.25 rad. Then the bench showed:

- `Topology`: `SIMULATOR / p9_arm/fake_arm/servo_1_joint_1 / sim · 20 Hz · drops not counted · <1 ms delay`, the same for the other two joints, and `Clocks: as sent`;
- `Raw channels · 6`: for example `p9_arm/fake_arm/servo_1_joint_1 · servo_1_joint_1.position 0.3 · 20 Hz No part`.

The header still read `Connected · no data yet` (defect 3). Screenshots: `itemP9_world_unmapped.png`; the earlier 1 kHz world in `itemP9_world_on_bench.png` and `itemP9_world_lag_1khz.png` (defect 2).

Model calls: 3 for the final `[Run on Live Bench]` turn (2 staged rounds and the closing answer). The two earlier world versions and their stops took 16 more (each `[Run on Live Bench]` 3, each "move off zero" 2, each `gazebo.stop` 2, and the first refused mapping 2).

## 7.3 Mapping: seen live (with a deviation)

The world's joints were unmapped (`No part` on every raw channel). The first two scripted `sim.map_to_parts` calls named the robot (`robot_id` = the fake arm). Both were refused before anything parked, with `no joint matched a part; nothing to map. Nothing was parked.`: once with joints `servo1..3` and once with `servo_N_joint_N` (defect 4).

The same call without `robot_id` parked the card. It reads `Review this action / Awaiting approval / Record the shown simulated joints as aliases of the shown parts (sim.map_to_parts) with channels=[...] provider='gazebo', session_id='...' / Approve / Reject / Review all 3 changes`. Its rows:

- `servo 1 (joint 1)`: Before `Not provided`, After `gazebo/p9_arm/fake_arm/servo_1_joint_1`;
- `servo 2 (joint 2)` and `servo 3 (joint 3)` likewise.

Approve wrote the three aliases (`Approval update: sim.map_to_parts approval recorded.`). The bench changed at once to `Gazebo p9_arm/fake_arm / Live · 3 parts / 115 findings`. It showed four windows, each span 3:

- `Data check` (`F106`, `Drops not counted`, `Units known`, `CANNOT BE CHECKED YET: one position channel, not 2 / mates_with relation / mounts relation / reset_count channel`);
- `Topology`, each joint now `Simulator › p9_arm/fake_arm/servo_N_joint_N › servo N (joint N)`;
- `Actuators · 3`;
- `Digital twin · SO_5DOF_ARM100_08k`.

The session's `counts` went from `ingested: 0` to `ingested: 2025`. Its `part_ids` became the three servos. Screenshots: `itemP9_map_card.png`, `itemP9_mapped_bench.png`.

Model calls: 3 for the turn that moved the joints and was refused at the map, 2 for the turn without `robot_id`, and 0 for the approval.

## 7.4 Save a test: seen live

The first scripted `bench.save_test` sent `"sweep": null` inside the routine. It was refused: `bench.save_test arguments are invalid and were not parked: None is not of type 'object'` (defect 5). The same call without `sweep` parked the card:

> Save this test
> P9 arm wave is saved to this project's .solus with 3 parts and 3 rules it must not raise.
> A test is a routine and a rule over findings. Running it opens a session in a world Solus started, and only the findings the bench's checks raise there decide it. Anyone in this project can read it in .solus, with the ids of its parts, and edit it there.
> Review all 10 changes · Save test · Not now

Every row, in order (each `before` was shown as `Empty string`, except the first row's `none`; defect 6):

1. `Test` — none → `P9 arm wave`
2. `servo 2 (joint 2)` → `in the test`
3. `servo 1 (joint 1)` → `in the test`
4. `servo 3 (joint 3)` → `in the test`
5. `Routine` → `joint trajectory · 4 s · 2 waypoints`
6. `At 1 s` → `servo 2 (joint 2) 0.5 rad, servo 1 (joint 1) 0.4 rad, servo 3 (joint 3) -0.3 rad`
7. `At 3 s` → `servo 2 (joint 2) -0.2 rad, servo 1 (joint 1) 0.1 rad, servo 3 (joint 3) 0.2 rad`
8. `Must not raise` → `sensor_frozen, stream_gap on every part at warning or worse`
9. `Must not raise` → `command_exceeds_limit on servo 3 (joint 3) at critical or worse`
10. `Notes` → `Waves three joints in the P9 arm world.`

That is 1 + 3 + 1 + 2 + 2 + 1 = 10, every row listed. The parts are in `part_ids` order. The tester had guessed the part ids' order wrongly (the first id is servo 2), and the card shows the truth: rows 2 to 7 name the parts the ids really are. Screenshot: `itemP9_save_test_card.png`.

`Save test` wrote the entry (`Approval update: bench.save_test approval recorded.`). `GET /solus` shows one `tests` entry: `kind: "sol"`, `author: "sol"`, `text: "P9 arm wave"`, the spec as shown, `running: null`, `last_result: null`, and a fingerprint. The Simulation panel shows the row: `P9 arm wave / servo 2 (joint 2), servo 1 (joint 1), servo 3 (joint 3) / 3 rules it must not raise / never run / On hardware it runs in your own live session, after you approve its card. / Run / Run on hardware` (`itemP9_test_row.png`). In `.solus`, the `Tests` section holds the node `P9 arm wave` (`itemP9_solus_tests_section.png`). Its panel reads `SOLUS NOTE / P9 arm wave / filed by SOL`, `AUTHORED BY SOL` (`itemP9_solus_tests.png`). As B (the row, its part words and an edit with no card): skipped, no second token.

Model calls: 2 for the refused save, 2 for the card turn and 1 after the approval (the resumed turn's answer).

## 7.5 Run it: seen live

`[Run]` on the row sent `Run the test <entry id> in sim.` Three rounds were staged:

1. **`bench.run_test {test_id, step: "start"}`** answered `ok`: `routed: true`, `next_tool: "gazebo.run_routine"`, `then: "Call bench.run_test with step judge when it returns."`, `run_id: null`. Its `session_id` was the tester's own bench session on that world: the test attached to it and opened no second session. Its `next_args`:
   - `session_id`: the owned world;
   - `model: "fake_arm"`, `routine: "joint_trajectory"`, `duration_s: 4.0`, `sweep: null`;
   - `joints: ["servo_2_joint_2", "servo_1_joint_1", "servo_3_joint_3"]`;
   - `waypoints`: `t_s 1.0` with `{servo_1_joint_1: 0.4, servo_2_joint_2: 0.5, servo_3_joint_3: -0.3}`, and `t_s 3.0` with `{0.1, -0.2, 0.2}`.
2. **The scripted `gazebo.run_routine`** with exactly those arguments answered `ok` with no card: `run: 84dd49ac-…`, `world: "p9_arm"`, `wall_s: 7.718`. Its readback samples end near the last waypoint (`servo_1_joint_1` 0.09996, `servo_2_joint_2` -0.205, `servo_3_joint_3` 0.197 at sim time 397.35 s).
3. **`bench.run_test {step: "judge"}`** answered `verdict: "not_judged"`, `reason: "rules_not_checkable"`, `failing: []`, `failing_count: 0`, `sim_run_id: "84dd49ac-…"`, `run_id: null`.

The sim Run was matched by its routed digest; `other_routine` and `not_finished` were not answered.

The verdict is honest for this world. The session's checks (`GET .../checks`) list, for each part, only `servo_N_joint_N.position` and `.velocity`. The unmet rules are `body_lag`, `controller_reset_under_load`, `sensor_frozen` and `sensor_out_of_range`. No command channel exists for `command_exceeds_limit`, and no clause has a checkable rule.

The row now reads `not judged · its rules could not be checked` (`itemP9_verdict_row.png`). `last_result` holds `where: "sim"`, the session id and the sim Run id, and `running` is `null` again. The attached session was left open by the judge (it was the tester's own), and the tester stopped it afterwards.

Model calls: 4 (the three staged rounds and the closing answer).

## 7.6 The refusals by hand: the rest seen live

- **PATCH with an unknown rule.** `PATCH /solus/entries/<the test>/payload` sent the stored spec with `pass_rule: [{rule_ids: ["sol_look"], part_ids: [], severity_at_least: "warning"}]`. It answered `422 validation_error`, `A pass rule names a rule the bench does not have.` The stored test kept its two clauses. `/healthz` answered `{"data":{"status":"ok"}}`. Model calls: 0.
- **`bench.run_test {where: "hardware"}` through a scripted turn.** `[Run on hardware]` on the row sent `Run the test <entry id> on hardware.` The staged round called only `bench.run_test {test_id, where: "hardware"}`. It answered `unavailable`: `Hardware routines are off on this Solus, so this test can run in sim only.` Nothing else happened: no card, no session (`duration_ms=0` in the tool log), the port untouched (`lsof` before and after printed no holder), `/healthz` ok. Screenshot: `itemP9_hardware_refusal.png`. Model calls: 2 (the round and the closing answer).
- **A scene id of another team's model**: not shown. No simulation model exists in any team reachable here.

## 7.7 Honesty check: seen live

`lsof /dev/ttyUSB0` printed no holder at the start, before the first world, before the hardware refusal, after the replay, and at the end. The port was never opened.

The proof started three Gazebo servers (`gz sim -s -r …/p9_arm.sdf`, one per world version). Each was stopped by the product's `gazebo.stop`, by the session id that `gazebo.open_world` printed (`3afc407a-…`, `85a4c28e-…`, `9380a11d-…`), through a scripted turn with no card (`gazebo.stop → ok`). After each stop, no `gz sim` and no API `gz-transport-topic` process was left, and the read route's `owned_running` went back to 0.

The companion was stopped by its own process group. The first instance's pid file held the exited wrapper's pid, so it was stopped by the group id of the `uv` process it had started. The fork's `gazebo_server.py` ended with it. At the end no `solus_companion`, `gazebo_server` or `gz sim` process is left, and `GET /bridge` answers `connected: false`.

## F3 (a sim session on the same part nodes): seen live, with a gap

- **Sim** (after the mapping): the bench showed `Data check`, `Topology`, `Actuators · 3` and `Digital twin · SO_5DOF_ARM100_08k`, each span 3, with header `Live · 3 parts`.
- **Real**: a replay of the fake arm was started over REST. In the add menu, `Fake arm` read `· connected`. `Pick single parts` was used to add `servo 1 (joint 1)`, `servo 2 (joint 2)` and `servo 3 (joint 3)`; one session stayed active. The bench showed the same four window kinds, each span 3 (`Actuators · 3`, `Topology`, `Data check`, `Digital twin · SO_5DOF_ARM100_08k`), with header `servo 1 (joint 1), servo 2 (joint 2) and 1 more / Live · 3 parts / 129 findings` (`itemP9_F3_real_windows.png`).

So the windows are the same. The gap: in sim, the Actuators tiles read `no data yet` on `Position`. In the replay they read `10.015°`, `20.018°` and `30.001°` (defect 8).

Model calls during the replay: 10, the bench's finding notices about the replay's old stall (1 planner, 6 answers, 3 narrations).

## F4 (looks during a test): as far as it can be shown

The test's session (`GET /bench/sessions/<id>` while and after the test ran) answered `looks: null` and `model_calls: {}`. No look count and no cap are shown for a sim session, which matches P7's scheduler answering False for sim sessions. Decision 6's "every 5 s while a test runs" cannot be proven here (7.8).

## 7.8 Cannot be proven here

Unchanged from part 1:

- a test on hardware (here the refusal `Hardware routines are off on this Solus…`);
- Isaac;
- looks at the 5 s cadence during a sim test (F4);
- a hosted API's panel;
- two members' tests at once;
- real model wording.

Also not shown here: B's view and B's edit (no second token), and the scene `[Run]` (no `simulation_model` on the copy; proven by P9-07 and P9-13).

## Model calls of part 2

`calls.jsonl` went from 94 to 142 lines: 48 scripted calls, 0 real.

| Steps                                                         | Calls |
| ------------------------------------------------------------- | ----- |
| Setup and 7.1                                                 | 0     |
| Two earlier world versions with their stops (one map refusal) | 16    |
| 7.2, the final `[Run on Live Bench]`                          | 3     |
| 7.3                                                           | 5     |
| 7.4                                                           | 5     |
| 7.5                                                           | 4     |
| 7.6                                                           | 2     |
| F3's replay (finding notices)                                 | 10    |
| The final `gazebo.stop` turn (round, answer, narration)       | 3     |

## What changed in the database copy (`solus_bench`), all through the product's routes and SOL's tools

- `attrs.sim_aliases` of the parts servo 1, servo 2 and servo 3 (joint 1 to 3) of the fake arm: `{provider: "gazebo", device_id: "p9_arm/fake_arm/servo_N_joint_N"}` (the approved card), with their version bumped.
- One `.solus` `tests` entry, `P9 arm wave` (`01a2134f-b9bc-7101-9af7-c381f3a261b1`), and its graph node. Its `last_result` is `not_judged` / `rules_not_checkable`.
- One sim Run `84dd49ac-ebeb-4968-b4c9-dc2d2fddf4a5` (`gazebo joint_trajectory`, origin `sim`).
- Three owned-world ledger rows, all ended.
- Five bench sessions, all ended: three Gazebo sim sessions and two fake-arm replays.
- New turns in conversation `01a212e6-…`, the replay's findings and notices, and the data events of each step.
- The refused calls (two map attempts, one save, the hardware run, the PATCH) wrote nothing.

## Defects or surprises (nothing was fixed)

1. **A joint at rest at exactly 0 streams nothing.** `gz topic --json-output` omits zero-valued fields (proto3 JSON). `joint_packet` drops a joint with no finite reading, so a still model at its zero pose gives no packet. The bench says `Connected · no data yet` and `Data check` says `Nothing has arrived yet`. To reproduce: open a world whose joints rest at 0 with a `JointStatePublisher`, then start the bench session. `gz topic -e -n 1` shows `axis1` with no `position`. Data appears only after a `set_joint_targets` off zero. Source: `livebench/src/livebench/sim/gazebo_source.py` (`joint_packet`, `_model_joint_packets`).
2. **A joint-state publisher at its default rate makes the bench fall behind without bound.** With no `<update_rate>`, `JointStatePublisher` publishes every physics step (1 kHz here, real-time factor 1.0). The bench session ingested at about 103 Hz. Topology's delay grew (`6.3 s` → `15.1 s` → `33.1 s` → `37.5 s delay`), and the raw rows read `last data 34 s ago` while values still arrived. The same world with `<update_rate>20</update_rate>` showed `20 Hz · <1 ms delay`. To reproduce: the first world version (`itemP9_world_lag_1khz.png`). Many stock and user worlds use the default rate.
3. **The header said `Connected · no data yet` while 6 raw channels streamed at 20 Hz.** The channels were unresolved (`counts: ingested 0, unresolved 1647`). The header changed only once the joints were mapped.
4. **`sim.map_to_parts` with the fake arm's `robot_id` matched nothing.** It answered `no joint matched a part; nothing to map`, although the joints `servo_N_joint_N` equal the parts' normalized names (`servo N (joint N)`). The same call without `robot_id` mapped all three. The candidate filter is `attrs.robot_id == robot_id` (`agent/tools/sim_mapping._candidate_parts`). The fake arm's parts on this copy apparently do not carry that attribute (the entity read shows no `robot_id`). The parts were seeded by a scratchpad script, so this may be the seed's gap, not the product's. Also, the telemetry rung did not match `servo3` for `servo 3 (joint 3)`: the parts hold their channel names only under `measured`, not in a part hardware config with telemetry.
5. **`bench.save_test` refuses `"sweep": null` in the routine.** It answers `bench.save_test arguments are invalid and were not parked: None is not of type 'object'`. bench-tools.md section 11 writes the routine as `sweep: {...} | null`, which suggests null is allowed. The refusal also comes from the generic schema layer, not from the section's closed sentence (`The test is not valid: its routine.`), and it echoes a value (`None`).
6. **Card rows whose `before` is empty read `Before: Empty string`.** This is on the `bench.save_test` card, nine rows.
7. **The checks route lists the sim position channels in `deg`.** `GET .../checks` names `servo_N_joint_N.position` with unit `deg`, but the Gazebo source sends `rad` (`gazebo_source._JOINT_UNITS = {"position": "rad", ...}`). The unit seems to come from the part's real configuration. A rule judging position against the part's degree bounds would read radians as degrees.
8. **F3: the sim session's Actuators tiles show `no data yet` on Position.** The tiles read the part's own channel (`servoN.position`), and the sim channel is `servo_N_joint_N.position`. A replay of the same parts fills the same tiles (`10.015°`). The windows match, but the data does not reach the actuator tiles in sim.
9. **The sim Run's time span covers only the readback.** `gazebo.run_routine` ran from 15:28:15 for 7.7 s of wall time (a 4 s routine). The filed Run `84dd49ac-…` has `started_at 15:28:22.34` and `ended_at 15:28:23.29`, and the add menu lists it as `gazebo joint_trajectory · 1 s · today`.
10. **A test's `run_id` is null although its session was not recording.** simulation.md section 8a step 12 gives null only with no recorder or when the session already records. Whether this API has a recorder for sim sessions was not checked.
11. **Sessions stopped over REST stayed on the bench as live entries.** After the tester stopped three Gazebo sessions with `POST .../stop`, the picker still listed three `Gazebo p9_arm/fake_arm` entries, one `Connected`. The header kept `Gazebo p9_arm/fake_arm / Live · 3 parts`. When a replay of the same parts started, the bench showed it under that stale Gazebo label. `Take off the bench` on that entry stopped the replay (`POST .../994859a2…/stop` at 15:31:28 from the page).
12. **The panel draws scene file names in capitals** (`P9_ARM.SDF` for `p9_arm.sdf`), which misstates names on a case-sensitive file system.
13. After a sign-in again, the Workspace's SOL sidebar kept `SOL HISTORY UNAVAILABLE — OFFLINE` until the bench was opened.

## Left as found or stopped

- The companion is stopped, and no `gz sim`, `gazebo_server` or `gz-transport-topic` process of this run is left.
- Every bench session has ended, and the bench is empty (one `Add to the bench`).
- The page is signed in as member A at 1440 x 900.
- The API and the renderer were never stopped or restarted.
- Scratch files remain under `scratchpad/p9live/`: the fork environment `mcp-envs/`, `worlds/p9_arm.sdf`, the companion's `home/` and logs, and the wrapper script, which reads the token file at start and holds no token.
