# SOLUSDEV-330 P1 live check (the bench as SOL tools)

Run on 2026-11-18 at commit `acc70a6a`, against the real API process on `127.0.0.1:8327`, the database copy `solus_bench`, Redis database 1 and the scripted model provider. SOL turns were real HTTP turns in Build with confirmation forced; only the model's words were scripted.

**What this check is and is not.**

- The Arduino on the desk is silent, and you accepted one restart, which the first open used on 2026-11-17. A new API process cannot tell that the port's settings from that open are still in place, so it asks before every open. I did not approve a second restart. The Arduino steps therefore show the detection and the restart gate with **no port opened**. A session on the Arduino itself was not started.
- Everything that needs data ran **on a recording**: the repo's synthetic fake-arm capture (`livebench/tests/fixtures/serial_fake_arm_stall.json`, one minute, six servos at 20 Hz), replayed through the real line driver by the dev `replay` provider, into the fake arm of `packages/api/tests/fixtures/fake_arm.py` seeded in the database copy.
- Not run live, and why: `bench.start_session` (it needs an onboarded part or robot of a real board, and onboarding the Arduino needs the open I did not approve; the replay provider is started over REST and is dev-only). It is covered by the scripted acceptance tests (`tests/acceptance/test_bench_tools_acceptance.py`).
- Setup done outside the product, in the database copy only: the fake arm was seeded with the test fixture; for the hidden-hardware step its entities were stamped with member A as onboarder (the fixture names none). The capture's event clock was moved to the present for all but the first replay (see B1).

## A. The Arduino (no port opened)

| Step | What I did                                                                                                | What I saw                                                                                                                                                                                                                                                       |
| ---- | --------------------------------------------------------------------------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| A1   | `GET /hardware/detected`                                                                                  | One device: `usb:port-5-1.2.3`, "WCH CH340 USB-serial bridge", headline "Possible Arduino connection", the microcontroller behind it unknown.                                                                                                                    |
| A2   | SOL turn: `hardware.inspect_device` on it                                                                 | The tool did not run. A card parked: title "Approve: restart the board to listen", body "This restarts the board to listen to it: `usb:port-5-1.2.3`.", buttons "Restart and listen" and "Not now". I chose "Not now": "You rejected this action."               |
| A3   | `POST /bench/sessions` with `provider: serial`, `confirmed_device_path: /dev/ttyUSB0`, no `allow_restart` | `409 restart_required`: "Opening this restarts a running board. Confirm, then send allow_restart.", `details: [{"device_ref": "usb:port-5-1.2.3"}]`. The path was matched to the detected device although detection lists it under its `/dev/serial/by-id` name. |
| A4   | `lsof /dev/ttyUSB0` and the node's change time, before and after                                          | Nothing held the port at any point. The node's change time stayed `2026-11-14 23:09:04`.                                                                                                                                                                         |

## B. The replayed fake arm (on a recording)

**B1. The capture with its own clock (2026-10-25).** `POST /bench/sessions` with `provider: replay` answered 201, subject `robot` "Fake arm". After 30 s: 3,354 packets ingested, six parts resolved, link `streaming`. The evaluator judged it and raised four findings (`tracking_error_stall` critical on servo 3, `rail_sag_correlated`, `time_to_limit`, `temp_trend_to_limit`). The live stream, though, sent every signal with `"points": []`: it keeps points by wall clock, and these are stamped three weeks ago. This is the gap P3 (one time axis) closes. For the steps below I replayed a copy of the capture whose event clock starts at the moment of the replay.

**B2. SOL lists, records and stops.**

- `bench.list_sessions`: one row, the six servos by name, each with its check summary (`references: {config: 5, derived: 4}`, `unmet: 5`).
- `bench.stop_session`: `{"status": "ended", "subject": {"kind": "robot", "name": "Fake arm"}}`. No card.
- A 4.5 s quiet replay (before the stall), then `bench.record` start: `{"status": "running", "subject": {"kind": "robot", "parts": 6, "source": "live"}}`. No card. The stream sent 23 telemetry frames in 3 s with points stamped at the present.
- `bench.record` stop: `"status": "completed", "packets": 468`.
- `bench.list_runs` for the arm: one run, "Quiet arm".
- `bench.open_run` (summary), then with servo 3 and `servo3.current`: a window from the manifest, `"source": "manifest"`, six buckets, low 0.48 to high 0.519 A.

**B3. The baseline card.** `bench.set_baseline` did not run; a card parked:

> **Make this session the baseline.** `Quiet arm` becomes the baseline of `Fake arm`, with 30 measured bands. There is no baseline yet to replace. [Set baseline] [Not now]

Its preview listed each part and channel, for example "servo 2 (joint 2) · servo2.current: no band → 0.48 to 0.52 A, 20 Hz, 78 samples". After approval the answer was `"baseline": true, "parts": 6, "bands": 30, "replaced": [], "replaced_hidden": 0`. In the database all six parts carry `attrs.measured`; servo 3's current band reads `lo 0.48, hi 0.519, hz 20.0, n 78, unit A`.

**B4. A value outside the band raises a finding.** I replayed the full minute (stall at 5 s) and had SOL record it. Twenty seconds in, the open findings included, beside the limit findings that lead:

- "servo 3 (joint 3) servo3.temperature reads 40.56 degC, above its baseline band of 35.97 to 36.03 degC for 2.0 s"
- "servo 1 (joint 1) servo1.voltage reads 7.231 V, below its baseline band of 7.39 to 7.41 V for 1.35 s" (and the same for servos 2, 4, 5 and 6: the stall sags the shared rail)
- "actuator 5 (joint 5) servo5.position reads 51.08 deg, above its baseline band of 40.9 to 47.19 deg for 1.95 s" (its command is a slow sweep, and the baseline was only 4.5 s long)

The session's checks read listed, per part, `references by source: {measured: 9, config: 5, derived: 4}`.

Two things to know from this step:

- Each condition was raised twice. The quiet replay's session was still open, and both sessions judge the same device ids. Two sessions on one board cannot happen with real hardware (a second start attaches or is refused as busy); the dev replay provider allows it.
- The second recording ended `truncated` after 4,651 packets: the run file is capped at 8 MiB today. P4 replaces it with full-rate recording.

**B5. Comparing.** `bench.compare_runs` (quiet against stalled): `divergences: 25`, `finding_deltas: 17` (for example `outside_baseline_band`, "new"), with the counts of what was left out of the answer. `bench.what_changed`: `entity_revisions: 6` (the six parts moved from revision 1 to 2 when the baseline wrote their bands) and `not_recorded: 14` (fields nothing records yet are reported as not recorded, not as unchanged).

**B6. A second member.** Member B was added through the product's invite and accept. The first project sits in a personal team, and inviting someone created a shared team instead, so I made a second project there, seeded the same arm, replayed and recorded 8 s as member A.

| What member B reads                          | Arm in the graph                              | After A kept the arm out of the graph |
| -------------------------------------------- | --------------------------------------------- | ------------------------------------- |
| `GET /bench/sessions`                        | the session, `mine: false`, no window summary | empty list                            |
| `GET /bench/sessions/{id}` and `/checks`     | 200, 200                                      | 404, 404                              |
| The session's stream                         | telemetry frames                              | closed with code 4404                 |
| `GET /bench/runs?subject=<arm>`              | the run                                       | empty list                            |
| `GET /bench/runs/{id}`                       | 200                                           | 404                                   |
| The run's saved file (`GET /artifacts/{id}`) | 200                                           | 404                                   |

Member A read everything in both states. After A put the arm back, B listed the run again.

One thing stays visible, by your decision 17: while the arm was hidden, `GET /findings` still gave member B its findings, with part names in the headlines ("servo 6 (joint 6) … has been silent for 1.1 s"). P1 did not widen that; it is what a teammate still learns about hidden hardware.

Two refusals of the product on the way, both correct: taking the arm out of the graph was refused with 403 until member A was its onboarder ("Only the person who onboarded this hardware can take it out of the graph."), and then with 409 until the parts were A's too ("servo 3 (joint 3) on Fake arm isn't yours to take out of the graph.").

## After the later fixes (`2ede980b`, `7f40161c`)

The third and fourth review rounds changed how a recording saves, so I repeated the recording path on each of those commits: the API started again, a 4.5 s replay, `POST /bench/runs`, stop, read back.

| Commit     | Result                                                                  |
| ---------- | ----------------------------------------------------------------------- |
| `2ede980b` | `completed`, 498 packets, no drops, six parts and six devices read back |
| `7f40161c` | `completed`, 504 packets, no drops, six parts and six devices read back |

The API was stopped after each; the serial port was never opened.

## Model calls

36 calls, all answered by the scripted provider; 0 reached a real provider. They are 14 scripted tool rounds across 15 SOL turns (one of them the turn resumed after the baseline card), each turn's routing and closing calls, and the finding narrator's calls. One run's ledger reads `model_calls: {"narrator": 1}`. During the check the gateway's own limit (20 calls a person a minute) refused one turn with `frequency_cap`; I spaced the turns after that.
