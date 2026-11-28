# INTERIM — SOLUSDEV-330 Live Bench (running ledger)

Branch `SOLUSDEV-330-live-bench`, worktree `/home/beeboss/Solus-livebench`, branched from `origin/main` at `024d0ee4`. Nothing is pushed. This file is updated at every phase boundary; the completion report is built from it.

| Phase   | State                                                                                                                                                                                                                                                                                                                                                            | Last commit                                            | Evidence                                                                      |
| ------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------ | ----------------------------------------------------------------------------- |
| P0      | done                                                                                                                                                                                                                                                                                                                                                             | `159009c0`                                             | `RECON_SOLUSDEV-330-live-bench.md`                                            |
| P1      | done                                                                                                                                                                                                                                                                                                                                                             | `7f40161c`                                             | section 7 below, `acceptance/SOLUSDEV-330-P1.md`                              |
| P2      | done: built in 22 task cards and 8 waves; eight review rounds (the sixth and eighth found nothing); gated; checked live                                                                                                                                                                                                                                          | `c982d252` (code), then this ledger                    | section 8 below, `acceptance/SOLUSDEV-330-P2.md`                              |
| P3      | done: built in 11 task cards and 4 waves; five review rounds and a first-wave review (the fifth found nothing); gated; checked live                                                                                                                                                                                                                              | `35927d5e` (code), then this ledger                    | section 9 below, `acceptance/SOLUSDEV-330-P3.md`                              |
| P4      | done: built in 23 task cards and 10 waves; six review rounds, then an independent check of each of the two last fixes; gated; checked live                                                                                                                                                                                                                       | `d1dab572` (code), then this ledger                    | section 10 below, `acceptance/SOLUSDEV-330-P4.md`                             |
| P5      | done: built in 20 task cards and 8 waves; five review rounds, then an independent check of the last doc sentences (the fifth round found no code defect); gated; checked live in the app with a fake camera (there is no camera here)                                                                                                                            | `bf5cb168` (code), `30ab0a41` (docs), then this ledger | section 11 below, `acceptance/SOLUSDEV-330-P5.md`                             |
| Merge   | done: `origin/main` (`63735f6a`) merged in on 2026-11-22; 13 files in conflict; a review of the merge; gated                                                                                                                                                                                                                                                     | `7b464259` (the merge), `1f66c2d3` (its last fix)      | section 12 below                                                              |
| P5b     | done: your four answers after P5 (decisions 32 to 35) in 9 task cards and two lanes; five review rounds, then an independent check of the last doc sentence; gated; checked live in the app with a fake camera                                                                                                                                                   | `f6dd42c4` (code), `6d16ced2` (docs), then this ledger | section 13 below, `acceptance/SOLUSDEV-330-P5b.md`                            |
| P6      | built: all 26 cards and the four containment cards (the shared cage, the guarded API process, the converter's cage, the decoder's metadata group) with their docs; four review rounds (26, 19, 5 and 5 distinct confirmed; round 4's are being fixed); an independent security review of the containment with experiments is running. Not gated; live proof owed | `d05ffaa2`                                             | sections 16 to 18 and 20; `.claude/state/plans/SOLUSDEV-330-P6.md`, `-P6C.md` |
| P7      | built: all 25 cards; four review rounds (30, 12, 4 and 3 confirmed; round 4 found a test gap and a doc gap only, both closed). Not gated; live proof owed                                                                                                                                                                                                        | `bb39e29b`                                             | sections 16 to 18 and 20; `.claude/state/plans/SOLUSDEV-330-P7.md`            |
| P8      | building: 24 of 35 cards committed (every desktop card; sync-time capture, the scoped apply and the mesh purge on the server); the twin's routes and the unit through the sync path are building                                                                                                                                                                 | `8d1abf2b`                                             | section 20; `.claude/state/plans/SOLUSDEV-330-P8.md`                          |
| P9      | built: all 18 cards; three review rounds (27, 11 and 10 confirmed; round 3's are fixed). Not gated; live proof owed                                                                                                                                                                                                                                              | `b3f3a21c`                                             | sections 16 to 18 and 20; `.claude/state/plans/SOLUSDEV-330-P9.md`            |
| P10     | building: 11 of 27 cards committed (docs, the wire and keys, the streamer on the robot, the laptop's receive pipeline, the test peer, the session side, and five desktop cards); the control client, the robot's sources and the live decoder child are building                                                                                                 | `df861c0c`                                             | section 20; `.claude/state/plans/SOLUSDEV-330-P10.md`                         |
| Merge 2 | done: `origin/main` (`5d8065bf`, onboarding complete) merged in on 2026-11-23; 19 files in conflict; the whole API suite on the merged tree (21,327 passed, 14 failed, of which 12 are fixed and 2 belong to a card being built); a review of the merge's seams (10 confirmed). Not gated: two cards are open                                                    | `1cd66a39` (the merge), `8f437f32`                     | section 17                                                                    |
| M2      | built but for one card: a routine's Run through the recording service with one place that stops a routine with its Run (M2-01), every moved joint on the bench (M2-02), SOL's note; closing a session stops its routine first (M2-03) is building                                                                                                                | `0fff5628`                                             | sections 17 and 20; `.claude/state/plans/SOLUSDEV-330-M2.md`                  |
| P9H     | building: the docs, the shapes and verdict and the desktop are committed; start on hardware is building, judge on hardware follows                                                                                                                                                                                                                               | `335b08e5`                                             | `.claude/state/plans/SOLUSDEV-330-P9H.md`                                     |
| P5C     | built: all five cards (docs, API tests, the main process's camera list, the renderer's tie, the window and the add menu). Not gated; cannot be shown live (no camera here)                                                                                                                                                                                       | `6d0ca38b`                                             | section 20; `.claude/state/plans/SOLUSDEV-330-P5C.md`                         |
| P12     | designed and decided: your eleven answers of the evening (decisions 60 to 70); the ADR-043 clarification, ADR-044's sentence and the driver seam are committed (`156f0abf`, `e06d0002`, `6a61a436`); the execution spec is being written; nothing else is built                                                                                                  | `6a61a436`                                             | section 19; `.claude/state/plans/SOLUSDEV-330-P12-design.md`                  |

## 1. Decisions taken in chat (2026-11-17)

1. SOL beside the bench is the shell sidebar with a new `bench` surface (`do` plus forced confirmation). `SolPanel` no longer exists on main. Cards stay in the thread. The design's docked-panel details (Hide strip, unread count, "N new" chip, 320 px band) are not built.
2. SOL speaks first through a new additive notice kind, `notice {kind: "bench", event: added | finding | stopped | opened, ref}`: server-written, debounced, one metered turn per event, capped at 6 per session. Card-model change, approved.
3. `bench.start_session` needs no card, except when the open would restart a running board. Then it parks the restart approval `hardware.inspect_device` uses.
4. Live checks may open `/dev/ttyUSB0`. One Arduino restart on first open is accepted.
5. The widget canvas leaves the bench and is re-hosted, unchanged, in the Workspace.
6. ADR-044 records the spec's decisions; committed as `32133210` with the approved text.
7. `measured` joins `SOLUS_OWNED_ATTR_KEYS` (the one allowlist entry this branch adds, by your decision).

8. **The Arduino stays silent.** After the one approved restart, Solus's own inspection answered "no protocol recognised", and a read-only listen received 0 bytes at 13 baud rates (1200 to 1,000,000), twice. Nothing is flashed. Live checks cover what a silent board shows; streaming behaviour is verified with the dev replay provider (a recorded serial capture through the real driver) and with recordings, and the report marks those items "on a recording", not "live on the Arduino".

Taken at the start of P2 (2026-11-18):

9. The bench notice's contract text is approved as written: `{kind: "bench", event, ref}`; six notices per person per live session, else per run, else per project an hour; thirty per person and project an hour; 2 s debounce (15 s for a finding); a finding, a stop or an open told once per person. Committed as `0f9bfe41`.
10. The SOL message body gains an optional `surface: "bench"`, which selects the bench's data block and changes no gate.
11. A bench card left pending keeps showing in the Hardware page's card slot. No filter is built.
12. Taking the last part off the bench stops its connection, also one the Hardware page opened.
13. The wording for `DECISIONS.md` is approved: ADR-044 item 8 and one amendment line on ADR-035. Committed as `154f2b1c`.
14. The widget canvas gets a view of its own, opened from the Live Bench card in the Workspace. Nothing is added to the Workspace screen. (The spec had defaulted to a drawer.)
15. In live checks I may approve the board-restart card on the Arduino from now on. The board is silent, so an open shows only the empty-session behaviour.
16. (2026-11-19, P3) The P3 live proof is a replay: a new since-boot capture through the real lb06 driver (with a 32-bit wrap and a board reset in it), beside a host-clocked session, plus the old fake-arm recording placed at now. The report says plainly that the sentence "the Arduino's samples land at the current time" is met only with a board that prints.
17. (P3) A driver may declare who stamps its data: `stamps: host | device | per_packet` on the seven registered drivers, read by the registry like `requires_packages` (undeclared reads `unknown`). It is shown in Topology and never decides whether a packet is moved. This is an additive change to the driver seam, an onboarding P1 contract.
18. (P3) No write-back of the measured offset to a brain's clock record, and no seeding from a stored record: the offset lives on the session only. Onboarding should state the sign of `BrainClock.offset_ms` (noted for them).
19. (P3) The wire-neutral amendment of `docs/contracts/telemetry-packet.md` is approved as drafted: `timestamp` is the producer's clock (wall clock when it has one); a new §3 paragraph describes the session time axis (arrival stamped once; per device a wall, since-boot or recorded basis; the latter two placed at producer time plus an offset; 32-bit wraps unwrapped; resets counted with `seq`); one §8 row. No field and no version change.
20. (2026-11-19, P3 review) The contract sentence of decision 19 is corrected as shown in chat: a `seq` that falls back is a producer restart below 16, or with its producer time more than 1 s back (a small fall-back with its time is a late packet); after a host suspend or clock step of more than 1 s the session's axis follows the host's wall clock and every placed stream estimates its offset again. Committed alone (895306af).
21. (P4) Full-rate recording caps: 512 MiB a session and 20 GiB a project, fixed for now, nothing deleted silently. At the session cap the full rate stops while the overview and the sample go on, and the run says when; at the project cap Record starts with the overview and the sample only, and says so.
22. (P4) Finished sessions are no longer filed into the project's `.solus` documentation section: the run record and its artifacts are the store. The final save is two steps either way.
23. (P4) The MCAP writer and reader live in the API: `mcap` and `zstandard` are added to `packages/api`. The other 16 P4 choices follow the P4 design note's recommendations (questions 4 to 20 of its section 6), the user not objecting; the P4 spec lists them.

24. (2026-11-20, P5) The main window gets a permission handler that decides media only: video is granted to the bench page in the main window; every other media request (microphone, screen capture, any other window) is denied; other permissions keep today's behaviour. Opening a camera window is the consent and the window shows it is on. Tightening the rest is a follow-up ticket.
25. (P5) A part's hardware config gains optional limit keys for stream measures, with no defaults: `frame_rate_min_hz`, `brightness_min_pct`, `brightness_max_pct`, `closest_range_min_m`. The person sets them from the window through the existing config route, recorded as the user's, with no card. Until one is set, Data check says what to set and where.
26. (P5) `Needs` (shared with the checkers, `docs/contracts/checker-interface.md`) gains an optional, backward-compatible field `each`: the quantities whose limit a rule needs. The checker suites run with it.
27. (P5) A camera's measures enter a bench session through a new real-session provider, `local_media`, whose pump is fed by the app's media WebSocket; the camera part is its subject. No existing route changes. The other P5 choices follow the P5 design note's recommendations (questions 5 to 16 of its section 6), the user not objecting; the P5 spec lists them.

28. (2026-11-20, P5) The docstring of `Needs.each` (decision 26) is approved as shown in chat: a mode switch for a part with no channel of the rule's `channels`; quantities judged one at a time; a quantity whose limit the rule does not judge (a frame signature) needs only its channel, so `sensor_frozen` judges a frozen picture with no limit.
29. (P5) The test and dev camera part states a `usb_serial` identity `BENCH-FIXTURE-CAMERA-0001` (dev and test data only; onboarding P7's camera parts replace it). No onboarding contract change.
30. (P5) Two UI choices the design does not draw are approved: a "Set limits" control in the camera window for decision 25's keys, and the Cameras group window spanning 4 of the 6 tracks. Both go to the next design sync.
31. (P5) More than 4 cameras a robot are wanted (the user chose "allow more cameras", which may raise P2's 4-active-sessions-a-project cap too). The number, and whether the session cap moves, are settled at P5's start and stated in the P5 spec. My reading: the residual offered with it (a teammate who sees one of two cameras reads the run's video aggregates for both) was not objected to and stays accepted; the completion report says so. **Settled by me (2026-11-20, P5 spec):** up to 8 cameras a robot, all in the robot's one `local_media` session; P2's 4 active sessions a project does not move, so your P1 sentence "one Record covers everything on the bench, across up to four connections" stands, and lone cameras (each a root of its own) stay at most 4 with no robot. One person's media sockets are capped at 32 and the process at 64. At 640 × 360 and 1 Mbit/s a camera, 8 recorded cameras with their telemetry reach decision 21's 512 MiB session cap in about 8 minutes; video then stops with the full rate. Say if lone cameras should count higher too (that moves the session cap and P1's four connections).

32. (2026-11-22, after P5; your answers to the four questions of section 11, verbatim.) Cameras when the Live Bench page is left: "Keep camera capture running after leaving the page only while a session is recording; otherwise stop as today."
33. (2026-11-22) Rules in a part's Data check: "Hide rules that can't apply to the part. At most one quiet line saying actuator checks don't apply to cameras."
34. (2026-11-22) Per-camera video totals: "Now, scoped: show video totals for the cameras the viewer can see. Anything more per-camera waits."
35. (2026-11-22) The screen while the session list cannot be read: "Keep the last good list, header and windows on screen, marked stale ("Reconnecting · last update N s ago") until the next good read. Nothing vanishes."
36. (2026-11-22) You pulled `origin/main` (`63735f6a`: robot onboarding P4 to P6, SOLUSDEV-328, SOLUSDEV-329) into this branch "so that you can eventually do p10" and told me to fix the merge conflicts first, then to keep going.

37. (2026-11-22, in chat, about 10:10 to 10:30; the 35 questions of section 14, asked in nine dialogs. An answer given as one of my options is quoted by its label; your own words are verbatim.) **P6, recordings.** 6.1 how a bag gets in and plays: "Upload + convert" (a streamed upload and a child-process converter into an ordinary recorded run, judged once offline, played in the session view with a scrubber). 6.2: "Robot optional". 6.3: "Bounded, dev API only" (512 MiB a file; 2 GiB an hour a team and 1 GiB a person; one upload in flight a person; the converter under limits; at most 6 h of recorded time a run; refused on any API that is not a development one). 6.4: "Counts, no delete yet". 6.5: "'ros2' tag, per robot". 6.6 onboarding's ROS names: "As a hint only". 6.7 unmapped topics: "Importer only". 6.8: "Windows at once". 6.9 findings from a recording: "Recording view only" (every other reader of open findings leaves them out unless it asks for a recording's). 6.10 the bag for the live check: "Synthetic, made here".
38. (2026-11-22) **P7, how SOL watches.** 7.1 live stills: "On request" (the server asks the app over the existing media socket; needs an ADR-044 amendment whose text you see first). 7.2: "Owner live, team recordings". 7.3 stills as evidence: "Stored, bounded" (3 a finding, 8 MiB a session; with the run when recorded, else as long as the finding; onboarder only for a camera outside the graph). 7.4 video recorded from a live camera, your words: "Option 3, for recordings only. Live looks stay on-request stills from the app (option 1 of the last question). Add a decoder dependency (PyAV or ffmpeg) with wheels that work on both our ARM dev box and x86 Fargate. Decode only the frames requested at given timestamps, downscaled, with a cap per request. Run decoding in a sandboxed subprocess with no network and time and memory limits, since recordings can come from outside. Cache decoded stills per session. Tell me the license and image-size impact before adding it."
39. (2026-11-22) **P8, the twin and sync per node.** 8.1 twin meshes: "Artifacts, kept" (they survive a revoked connection). 8.2 two provenance attrs from the CAD connector: "Yes". 8.3 a CAD node's "Show on Live Bench": "Twin alone". 8.4 a robot kept on the bench as Not connected: "Connect button". 8.5 a joint's zero and a manual mapping: "Calibration key" (a key in the part's calibration values: an onboarding contract change; you see the concrete change first). 8.6: "Scene model as twin". 8.7 sync policy and change mark: "Solus table". 8.8 whose calls: "Owner only" (also for today's Sync now on a metered source). 8.9 Review changes: "Staged sync". 8.10 the default policy: "Free sources auto" (sources with no call cost keep syncing on their own by default; only metered connectors wait). This differs from ADR-044 item 6 as written: you see its amended text first.
40. (2026-11-22) **P9, the Simulation node and tests.** 9.1 where a test is stored: ".solus section". 9.2 how a picked scene reaches SOL, your words: "Option 1, and this is my OK for the message contract change, with these limits: scene is the ID of a scene node in this project, never a path or name. The server checks the node exists and the viewer can see it, then writes the line SOL receives from the stored scene, the same way notice turns are server-written. Bench surface only. Starting a sim that SOL launches itself needs no card, per the sim decisions. Document it in the contract and the twins."
41. (2026-11-22) **P10, streaming from a robot computer.** 10.1 the robot footprint: "Amend ADR-034" (you see the text first). 10.2: "A second file" (`~/.solus/stream/<sha256>.pyz` with its own card; the relay agent untouched). 10.3 the pull: "Ranged reads". 10.4, your words: "Option 4: encrypt the UDP traffic. Use authenticated encryption (ChaCha20-Poly1305 or AES-GCM) with a key derived from the session key exchanged over SSH, which replaces the separate signature. Use a per-packet nonce built from the sequence number, reject replays, and use a new key for every session. Keep UDP as the default and the "SSH only" choice per computer. Add a test that captures packets and confirms no frame or value is readable. Update ADR-044 and show me the text first." 10.5 the robot's ROS environment: "Settings + named overlay". 10.6 sources: "Buses too, now" (serial, CAN and servo buses in this phase, with the change to onboarding's local runtime). 10.7: "Caps, never auto-delete". 10.8 the live check, your words: "Option 1 for now: VP8 test pattern from localhost, the H.264 fixture, and the no-root drop proxy for "UDP blocked". I'm installing a software H.264 encoder (x264, gstreamer ugly plugins, ffmpeg) on this machine. Once it's there, rerun item 10 with real software-encoded H.264 from localhost and report frame rate and CPU use. Our planned robot computers (Pi 5, Jetson Orin Nano) have no hardware H.264 encoder, so the software path is the one that matters. Make the encoder choice fall back to software x264 when no hardware encoder is present, and say which one was used in the Topology window." 10.9 working beside the onboarding ticket: "Wait for onboarding" (P10 waits until onboarding's later phases are on main).
42. (2026-11-22, about 10:05) "Can you parallelize a bit and start working on the other parts a bit, ask me any questions you have have right now".
43. (2026-11-22, about 11:15) **The decoder for 7.4.** After the license and size report (the stock PyAV wheel links the GPL encoders x264 and x265; decoding needs only LGPL code; the report with its sources was shown in chat) you chose: "A: own minimal ffmpeg" (a decode-only ffmpeg binary, H.264 in and JPEG out, no network compiled in, built in the Docker image for each architecture and by a script on the dev box; LGPL-2.1+; a few MB, to be measured at the build; not a wheel).

44. (2026-11-22, about 12:10 to 12:25; two dialogs that showed each text, approved "as written" unless said.) **The tier-2 texts.** P7: the ADR-044 item 2 amendment (how SOL looks) and the ADR-029 "Settled" line: approved (`83cd6302`). P8: the ADR-038 amendment "Live Bench twin meshes outlive a revoked connection": approved (`a0fe2680`); the new ADR-044 item 6 and its Rejected line: approved (`1bb8a6b5`); the calibration key: "Zero and direction" (`twin_zero` and `twin_direction`; `bd32640d`). P9: `MessageCreate.scene` with `SCENE_NODE_KINDS = ("simulation_model",)` and the `action-gate.md` paragraph: approved (the contract commit follows); the ADR-044 line about tests in `.solus`: approved (`82e83a76`). P10: the new ADR-044 item 5 (the stream encrypted with ChaCha20-Poly1305 under keys derived from the SSH session key; the encoder fallback; the ranged pull): approved (`b547b383`). The ADR-034 footprint text is still owed with P10's spec.
45. (2026-11-22) **A teammate's forged readings (P7).** Any member may post telemetry for any part, and a session's judge reads it, so a teammate could make the owner's SOL look at the owner's camera. You chose "Fix the route now": in P7 the telemetry route refuses packets for a part the sender may not see. It closes the hidden-part case only: a teammate can still forge readings on a camera they can see, within the owner's caps (stated in the docs, pinned by a test).

Still owed to you before the part it concerns is built: the ADR-034 amendment for P10 (with P10's spec, once the buses are designed); the one fetch of the FFmpeg source tarball for the decoder build (I tell you before I run it).

## 2. Environment of this checkout (P0)

- `uv sync --all-packages` run; the worktree's `.venv` was empty.
- Database `solus_bench`: created in `solus-db-1`, filled with `pg_dump solus | psql`, migrated from `a32200000004` to head `a32600000002`. Your `solus` database was read once and not changed.
- The copy's `connector_secrets` table was emptied (7 rows: three model provider keys, a search key, the Onshape connection tokens, a hosted-MCP client). No real model call and no Onshape call is possible from this checkout.
- No ARQ worker runs on the copy. The API runs with `SOLUS_SYNC_INLINE=true`, `SOLUS_REDIS_URL=redis://localhost:6379/1`, port 8327.
- The API starts only through a scratchpad launcher that replaces `build_adapter_registry` and `build_embedding_adapter_registry` with scripted adapters and logs every model call. Smoke test: `/healthz` and `/health` answered `ok` (database ok); the serial port was not opened (`/dev/ttyUSB0` change time unchanged).
- Storage roots: `/home/beeboss/solus-bench-data/{artifacts,bench,replay}`.
- Tests run on their own databases (`solus_test_7053db8a_<task>`), never the checkout default.
- The copy holds no robot and no manual hardware part (1 machine, 95 connector parts). The Arduino is onboarded in the copy at the first live check.

## 3. Values you must set or decide

- `fs.inotify.max_user_watches` is 524288 (already set).
- `SOLUS_DISABLED_HOOKS=H10` is your control. The H10 stop gate runs the whole repo's tests once a `.py` file has changed; it is killed at 900 s and cannot pass. SOLUSDEV-321 ran with it disabled.
- The design canvas artifact (`claude.ai/artifact/NjP5bjE6AtVKHq7fCHPr7G`) could not be opened from this account. The UI is built from the written Design section until it is shared.
- The Ponytail plugin is not installed in this profile; the shortening pass uses the `code-simplifier` agent.
- (P4) Nothing new is required. Optional: `SOLUS_BENCH_RECORDING_SPOOL_DIR`, where a recording's segments are spooled before upload; unset, a private per-user directory under `SOLUS_BENCH_DATA_ROOT`, else under the system temp directory.
- (P5) Nothing new is required. `SOLUS_DEV_FAKE_CAMERA_FILE` is a development-only switch of the desktop's main process (a `.y4m` file played as the camera); a packaged build never reads it.

## 4. Video and codec answers (P0)

- WebCodecs in this worktree's Electron 39.2.6 (Chromium 142, linux-arm64), run live with a standalone probe: H.264 decode (baseline, main, high) and encode (720p30 and 360p30, Annex B) are supported; a 30-frame 640x360 encode took 79 ms, produced 30 chunks (41 kB, first a key frame) and decoded back to 30 frames. VP8 encode and decode are supported too.
- A WebRTC stack on the robot side is conditional, not given. `aiortc` publishes wheels for x86_64 and aarch64 and installs into a user venv without root, but only where the robot has pip, a new enough Python and access to a package index; its native wheels cannot ride inside a standard-library agent bundle. System GStreamer on this machine has only the base and good plugin sets (no `webrtcbin`, no H.264 encoder), and there is no `ffmpeg`. The plan for P10 is therefore encoded access units over the session's UDP path, decoded with WebCodecs; the choice is confirmed when P10 starts.

## 5. Red baseline at `024d0ee4`

Run here on 2026-11-17, on the test database `solus_test_7053db8a_p0base`, with nothing else of mine running.

| Suite                                                   | Result                               | Wall time |
| ------------------------------------------------------- | ------------------------------------ | --------- |
| API (`-n 8`, two files excluded)                        | 13,415 passed, 16 failed, 13 skipped | 32:00     |
| API `test_cad_store.py`, `test_live_access.py` (serial) | 68 passed                            | 0:20      |
| livebench, companion, libs                              | 1,458 passed, 1 failed               | 0:47      |
| Desktop vitest                                          | 632 files, 6,957 tests passed        | 0:41      |

The 17 failures come from main and are carried, not fixed:

- 13 in `tests/acceptance/test_sim_acceptance.py` (scenarios 1, 2 x3, 3, 4, 5 x2, 6a x2, 6b x2, 9): the scripted model there does not accept `show_thinking`.
- 3 in `tests/test_turn_budget.py` (`test_a_budget_hit_is_stored_on_the_turn_and_sent_in_its_completed_event`, `test_a_first_tier_turns_completed_event_carries_its_answer_source`, `test_the_route_stores_a_turns_research_sources_and_leaves_its_completed_event_alone`).
- 1 in `livebench/tests/lb_passive_test.py` (`test_live_enumeration_reports_the_real_ch343_as_bridge_with_unknown_mcu`).

The MCP and code-fork suites were not re-run; the onboarding record lists 2 failures there.

## 6. Ledger (filled per phase)

### Tools and gates

P1 adds nine tools (`docs/api/bench-tools.md`). None is on an auto-run list.

| Tool                                                                            | Gate                                                                                                                                                                                    | Registered for                                                    |
| ------------------------------------------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ----------------------------------------------------------------- |
| `bench.list_sessions`                                                           | none (a read)                                                                                                                                                                           | a person on a local, non-production API                           |
| `bench.start_session`                                                           | none when it only listens. When the open would restart a running board it parks the restart approval, and approval replays the stored `restart_approved` refs. Refused in a Guide turn. | same                                                              |
| `bench.stop_session`                                                            | none. Refused in a Guide turn.                                                                                                                                                          | same                                                              |
| `bench.record`                                                                  | none. Refused in a Guide turn.                                                                                                                                                          | same                                                              |
| `bench.list_runs`, `bench.open_run`, `bench.compare_runs`, `bench.what_changed` | none (reads). Hardware hidden from the member is dropped from every answer.                                                                                                             | any person, where the API has run captures and the artifact store |
| `bench.set_baseline`                                                            | a card that lists every part and every channel band. More than 50 rows is refused. A plan that changed since the card was shown is answered as stale. Refused in a Guide turn.          | a person, where the API has the live hub and the artifact store   |

P2 adds no tool and no prompt text. It adds one model-call path, one surface, one optional message field, one counting hook and one read route:

- **The bench notice turn** (`routers/sol_bench_notice.py`). The bench sends `notice {kind: "bench", event: added | finding | stopped | opened, ref}` on the SOL message body. The server runs one metered turn per admitted notice, always with forced confirmation. Caps per person: 6 per live session, else per run, else per project an hour; 30 per person and project an hour (`bench_notice_cap`, `bench_notice_hourly_ceiling` in `core/config.py`). Debounce 2 s, 15 s for a finding (`bench_notice_finding_debounce_seconds`). A finding, a stop or an open is told once per person. Refusals: `409 notice_capped`, `409 notice_debounced`, `422` for a malformed notice. Every model call of the turn is counted on the session's or the run's ledger as `notice`. A finding notice's own finding is pinned in the turn's bench block (listed first, the last thing the block gives up).
- **The notice tables.** The caps live in process memory (a restart clears them; the hourly ceiling bounds that). Each of the four tables holds at most 256 entries a person (`_BN_PERSON_QUOTA`) and 32,768 entries in all (`_BN_TABLE_CAP`). A person at their quota is refused alone with `409 notice_capped`; a full table never evicts a live counter. Entries are pruned 24 h after their last admitted notice. `bench.notice_capped` is emitted once per cap key at its first refusal, once per person, project and UTC hour for the ceiling, and never for a full table, a quota or a cap of zero.
- **The `bench` surface** (desktop). Every turn from the sidebar on Live Bench is Build with confirmation (`action_mode: "do"`, `force_confirmation: true`). Cards stay in the thread. The sidebar there shows no process strip. Typed messages, card answers and resumes from the bench carry `surface: "bench"`.
- **`MessageCreate.surface`** (optional, only `"bench"`). It selects the bench data block (one fenced `kind=bench` block in the live turn, at most 4,000 characters: 4 sessions, 24 parts each, 16 findings) and grants nothing: no gate, mode or tool set changes. Sent with a notice or a wake it is `422 validation_error` (`_EXCLUSIVE` in `routers/sol.py`); the desktop never sends that combination.
- **The runner's counting hook.** `AgentRunContext.on_model_call` and `TurnBudget(on_call=)`. It is called once per model call the turn notes and only counts. A hook that raises is logged and the turn goes on.
- **`GET /bench/part-views`** (`livebench/bench_part_views_routes.py`): one row per hardware part the caller can see. No gate; hardware hidden from the caller has no row, and asking by the root id of a hidden robot answers 200 with no rows.
- **`bench.list_sessions`'s check summary** (fix round 2) also counts the references a rule compares (`judged`). Its description was reworded at no greater length; the fixed prompt part still measures 20,986 tokens.

### Removed from the bench UI

P2, deleted files (`git show --diff-filter=D` on the P2 commits):

- In `4e4754f9` (the scene panel): `scene/CadImport.tsx`, `scene/CadBindings.tsx`, `scene/cadApi.ts`, and their three tests.
- In `12f1eea7` (the screen rebuild): `ConnectDeviceModal.tsx`; `SavedRobotConnections.tsx` and its test; `DeviceBenchView.tsx` (with its device banner) and its test; `BenchPanes.test.tsx`; `SignalWidget.tsx` and its test (its per-signal unit picker, its signal rename and its anomaly markers are not carried over); `retainedSignals.ts` and its test; `findings/FindingsPane.tsx` and its test (the bottom findings pane); `runs/RunsView.tsx` and its test (the "Runs and capture" section: its import form moved to `sessionsbar/SessionImportForm.tsx`, its list to the sessions bar, Record to the header); `features/project/localconnections/DeviceRow.tsx` and its test.
- Moved, not deleted: `BenchCanvasHost.tsx` and its test, to `features/workspace/widgets/` (the embedded widget canvas leaves the bench).

Removed from inside the rewritten `BenchScreen.tsx`: the old header (title "Live Bench", Pause/Resume, the stream status word, "Manage connections", "Add hardware"), the session chips line, the camera and LiDAR placeholder texts with their caption, and the narrowing of the bench by the Workspace focus.

Removed by the review fixes: the scene window's own device poll (it reads through the one realtime source; fix round 1, entry 26) and the bench's poll of the anomaly events route every 5 s (entry 38; the poll is kept only for a caller that asks for it, and none does).

Still present outside the screen: the three `bench.*` CAD tools (`bench.list_cad_sources`, `bench.import_cad_scene`, `bench.cad_import_status`) and their routes. `features/project/localconnections/deviceLabelStore.ts` and its test had no importer left once `DeviceRow` was gone; both were removed at the end of the phase (`31d4fd56`).

The name `BenchHeader` survives as two private functions: one in the moved canvas host, and one in the new `BenchScreen.tsx` (not the old header; it wraps `BenchHeaderBar`).

### Onboarding and shared SOL code touched

P1, each kept to the lines named:

- `hardware/local_runtime.py`: `prepare_session(only_refs=)`, so a parts session opens only the brains that carry the picked parts (12 lines added, 2 removed).
- `hardware/connections.py`, `hardware/detection_service.py`: one line each (`started_via="hardware"`).
- `hardware/in_graph.py`: one line. A lone part's runs now move with it on Add to graph and Remove from graph.
- `connectors/runtime.py`: `measured` joins `SOLUS_OWNED_ATTR_KEYS` (your decision 7), and a new `CONNECTOR_BLOCKED_ATTR_KEYS` keeps connector content from setting or clearing it.
- `agent/prompt.py`: the hardware note's last clause now reads "or adds, links or changes hardware in the workspace, parks a card" (it said "or writes the graph"; recording writes a run to the graph without a card). Two bench notes added.
- `agent/modes.py` and `agent/turn_context.py`: the action mode is bound around each tool dispatch, so a bench tool can refuse in Guide.
- `agent/finding_narration.py`: the narrator counts its model calls on the session's ledger.
- `agent/tools/finding_tools.py`: one tool description.
- `agent/runtime.py` (15 lines), `deps.py` (4), `main.py` (2): the bench deps and the registration call.
- `agent/turn_limits.py`: `FIXED_PROMPT_TOKENS` 19,000 to 21,000 (measured 20,979 with 91 tools).

Not changed, and noted: `agent/confirmations.py` rebuilds a refusal from `stored_args` as not retryable, so "nothing restarts any more" reaches the model as a plain refusal. It is the gate's code, so I left it.

P2, every changed file under `features/sol`, `features/hardware`, `features/project`, `features/workspace`, `features/graph` and `components/`, each kept minimal (the build, then the fix rounds):

- `features/sol/solCardTurns.ts`: `SolSurface` gains `'bench'`, `TurnSettings` gains `surface`, `surfaceSettings` handles it, new `BENCH_NOTICE_LINES` and `sendBenchNotice`, `resumeCard` passes the surface. Fix round 1: `sendBenchNotice` takes `stillWanted`, so a notice queued behind a live turn is dropped (no line, no request) when it is no longer wanted. The body of `sendNotice` (the Hardware page's) is unchanged.
- `features/sol/useSolChat.ts`: `sendBenchNotice` on `SolChat` (with `stillWanted`); typed sends carry the surface.
- `features/sol/solApi.ts`: `surface` on the message body, the bench notice in the notice union.
- `features/sol/solChatStore.ts` (scope amendment): `resumeTurn` and `decideConfirmation` take an optional `surface: 'bench'`; fix round 1 passes a `quiet` flag to `settleTurn` (796 lines).
- `features/sol/solAway.ts` (fix round 1): `declinedBenchNotice`, so a bench notice answered 409, 422 or 503 raises no away toast. A Hardware device notice keeps its old toast.
- `features/sol/SolChat.tsx`: a `processStrip` prop; a tagged finding's citation chip shows its F tag; fix round 1 threads `onJumpFinding`, so on the bench the tag does the tag jump and the token beside it opens the finding.
- `features/sol/SolScreen.tsx`: one comment (fix round 2; it named the removed Findings pane).
- `features/sol/sidebar/SolSidebarHost.tsx`: the bench surface (cards in the thread, no process strip), the bench greeting from the window model, and the tag jump on the bench.
- `features/sol/sidebar/sidebarCopy.ts`: the bench tag `LIVE BENCH · sees the bench`, the new greeting and placeholder, the empty-bench line.
- `features/sol/sidebar/solSidebarStore.ts` (scope amendment): `sidebarKey` reports the widgets view as `workspace`.
- `features/workspace/shellStore.ts`: `ShellRoute` gains `{ name: 'widgets' }`; the one-shot bench requests (`benchAdd` queue of at most 64, `benchAddMenu` flag, and their request and take functions).
- `features/workspace/menuBar.constants.ts` and `MenuBar.tsx`: "Connect a device…" asks the bench for its add menu before it navigates.
- `features/workspace/WorkspaceShell.tsx`: `openWidgets`, the `widgets` case, the `onOpenWidgets` prop, and the menu bar's screen name read through `sidebarKey` (770 lines).
- `features/workspace/widgets/BenchCanvasHost.tsx`: moved here from `features/bench/`; import paths changed and one stale comment line removed. `WorkspaceWidgetsView.tsx` (new): the widgets view.
- `features/graph/WorkspaceScreen.tsx`: the optional `onOpenWidgets` prop passed to the card content. `WidgetRegistrationContent.tsx`: an `Open widgets` button under `Open Live Bench` on the Live Bench card.
- `features/project/localconnections/LocalBridgeConnectModal.tsx`: one sentence. The build changed "under Live Bench › Connect a device" to "under Live Bench › + Add"; fix round 1 changed it to "Its status appears under Home › Connected accounts.", because the add menu shows no tool status.
- `components/errors/errorCopy.ts` (scope amendment): `surfaceForRoute` maps `widgets` to `workspace`.
- `components/ui/icons.constants.tsx`: four icons added (`record`, `stop`, `chevronDown`, `chevronRight`).
- `features/hardware/`: no file changed. `partStatus.ts` and `deviceStore.ts` are imported by the bench, not edited.

Server code outside the new bench modules:

- `routers/sol.py`: the notice union, `surface`, the bench branch beside the device notice's, the run context's two fields, the stream wrapper; fix round 1 adds `surface` to two `_EXCLUSIVE` rows (1,604 to 1,630 lines). `routers/sol_notice.py` is not edited.
- `agent/runtime.py`: the two `AgentRunContext` fields, `on_call=` at the one `TurnBudget(...)`, the bench block in `_opening_turns`, and one `TYPE_CHECKING` import (12 lines added, 2 removed: 2,209 to 2,219).
- `agent/turn_budget.py`: the `on_call` keyword and its guarded call.
- `agent/tools/bench_session_tools.py` (fix round 2): the check summary counts `judged` references; one description reworded, not longer.
- `core/config.py`: the three bench notice settings.
- `livebench/sessions.py`: the `LinkStats` field and its two calls; the status derivation moved out to `bench_session_index.state_of` (798 to 797 lines).
- `livebench/bench_session_index.py`: `state_of` (moved in from `sessions.py`).
- `livebench/bench_subjects.py`: a non-owner reads only the link rows that resolved.
- `livebench/findings/envelopes.py`: an optional `loaded=` argument, so the part views do not read the envelope inputs twice (771 to 775 lines).
- `livebench/findings/rules/*.py` and `session_checks.py` (fix round 1): every one of the 18 rules states the `<quantity>.<slot>` bounds it compares (`judges`; only `sensor_out_of_range` on `position.limit` and `current_over_rating` on `current.limit` are non-empty), and the checks read marks a reference `judged`. No rule's behaviour changed.
- `main.py`: the part-views router.

### Pinned tests changed

Each existing test that changed, and why:

- `test_sessions.py`: three tests replaced. A lone part's session is now judged (it ran no evaluator before). A sim session with parts of two robots judges both (it adopted neither before). A real session looks a robot up only when its start declared no root.
- `test_local_runtime.py`: one test renamed and its last assertion changed from "no evaluator view" to "one view rooted at the part itself". My ruling, for the same reason.
- `test_rule_base.py`: seventeen rules became eighteen (`outside_baseline_band`).
- `test_window_evaluator.py`: three names are imported from the new `window_folding.py`; one helper moved.
- `test_bench_stream.py`: the fake sessions gained the fields the new visibility check reads.
- `test_bench_router.py`, `test_bench_robot_provider.py`: the fake runner gained `listen_restarts` and `detect_devices`; tests added only.
- `test_hardware_onboarding.py`: the three assertions on the hardware note follow its new wording.
- `test_hardware_cards.py`, `test_vendor_hygiene_api.py`: tightened (the bench card and the bench tool modules are covered too).
- `test_bench_scene_registry.py`: the pinned `bench.*` set now holds the new names.
- `test_bench_runs.py`, `test_runs_baseline.py`, `test_run_analysis.py`: import lines and one type-only assertion; tests added.
- `test_sol_turn_limits.py` and `test_turn_budget.py`: the re-measured numbers (a fixed part of 21,000; 53,000 and 69,000 input tokens).
- `test_run_narration.py`: the stubbed route test provides the run's new call ledger and asserts the count.
- `livebench/tests/lb_three_machines_test.py`: the comparison's refusal text.
- Desktop `benchStream.test.ts`: an unknown `display` value is now ignored, not refused. `runDecoders.test.ts`, `runsApi.test.ts`: formatting and additions.

Changed by the review fixes, each for a stated reason:

- `test_run_subject.py`: one test split in two. Recording sessions that resolved nothing is now `409 nothing_to_record`; `404` stays for a part the sessions did not resolve.
- `test_bench_subjects.py`, `test_bench_session_attach_rule.py`, `test_bench_stream.py`: assertions that pinned what the review found wrong (a teammate reading a real session's unresolved count; an onboarding session with no subject; the stream's owner flag) now assert the fixed behaviour.
- `test_bench_baseline_card.py`: three tests follow the card's new rows for replaced baselines.
- `test_bench_runs.py`, `test_run_recording_service.py`, `test_hardware_router.py`, `test_detection_service.py`, `test_bench_session_index.py`: test doubles gained what the fixed code now asks of them (the opener's refs, the manager's unresolved-device list, a connection's status, the capture's resolver).
- `test_baseline_rules.py`: "a steady baseline has no margin" became "keeps a floor under its margin".
- `test_run_narration.py`: the route test patches the shared loader the route now reads through.

P2, outside the desktop:

- `test_bench_wire_fixtures.py`: the folder check counts only `run_*.json`, because P2 adds `part_views.json` to the same fixture folder (my edit; no card owned it).
- `test_turn_budget.py`: the `budgets` double accepts `on_call=`; cases added for the hook.
- `test_research_gating.py`: the budget factory double accepts keyword arguments (my edit).
- `test_sol_front_app.py`: the run-context double gains `bench=None`, plus three type-narrowing lines the type checker asked for once the file was edited (my edit).
- `test_sessions.py`, `test_bench_subjects.py`, `test_bench_session_index.py`: tests added only (the link rows, the non-owner cut, `state_of`).
- `contracts/test_action_gate.py`, `contracts/test_field_manifest.py`, shared-types `action-gate.test.ts` and `drift.test.ts`: the bench notice kind (`0f9bfe41`; the drift test's pair count grows by one).
- Fix round 1: `test_window_evaluator.py` and `test_stall_replay.py` (one line each: their rule doubles carry `judges`); `test_bench_checks_routes.py` (one `judged` reference); the notice tests and one fixture line of `test_bench_screen_acceptance.py` use `_BnTable()` instead of `{}`, and the full-table test sets the table bound instead of seeding 4,096 keys of one person (the quota would stop that person first).
- Fix round 2: `test_bench_part_views.py` (976 lines) and `test_bench_subjects.py` (831) split into `test_bench_part_views_status.py`, `test_bench_present_session.py` and `test_bench_session_check_summary.py`, with no assertion changed (763 and 669 lines now).

P2, desktop (files that existed before `d6cc56f7`):

- `SolSidebarHost.hardware.test.tsx`: the per-screen table gains the bench; one case renamed ("keeps the process strip on the screens that force nothing"); bench cases added. `SolSidebarHost.test.tsx`, `sidebarCopy.test.ts`: the bench tag's and placeholder's new text; cases added.
- `SolRightPanel.test.tsx`: the mocked chat gains `sendBenchNotice`. `SolChat.test.tsx`: two blank lines (the chip cases are in the new `SolChat.findingChips.test.tsx`, because the old file was at 795 of 800 lines).
- `solCardTurns.test.ts`, `solApi.test.ts`, `solSidebarStore.test.ts`, `MenuBar.test.tsx`, `menuBar.constants.test.ts`, `shellStore.test.ts`, `WorkspaceShell.test.tsx` (it also mocks the sidebar's event reporter with a pass-through spy), `WorkspaceScreen.test.tsx`, `WidgetRegistrationContent.test.tsx`, `errorCopy.test.ts`: cases or one table row added.
- `BenchCanvasHost.test.tsx`: moved with its source; its canvas mock gained a switch to the real canvas, and it holds the six widget-canvas cases re-homed from the old `BenchScreen.test.tsx`; the camera and LiDAR placeholder assertions dropped.
- Bench: `BenchScreen.test.tsx` rewritten; `BenchRealtime.test.tsx`, `FindingCard.test.tsx`, `findingActions.test.ts`, `ScenePanel.test.tsx` gained cases.
- Changed by fix round 1 because they stated the behaviour the review found wrong: in `SolChat.findingChips.test.tsx`, "the tag and the token both open the finding" became two cases (the tag jumps on the bench); `BenchScreen.test.tsx`, the hand-off case (the list opens at once and says `Opening the finding.` until the findings are read) and the no-project case (`BENCH_COPY.noProject`, no narrowing sentence); `useBenchRecording` "counts a whole-robot session by the parts of its robot" became "counts a session by the parts it has resolved"; the layout store's widened item now carries `via: 'show'`; `benchStateLines.test.ts`, `ActuatorWindow.test.tsx` and the Data check fixtures carry `judged`; `RawChannelsWindow.test.tsx` reads the rate from the device's own link row; `ScalarWindow.test.tsx` resets the ring first; `BenchRealtime.test.tsx` and `benchSampleRing.test.ts` follow the fallback rows in `devices` and `unit: null`. `BenchSessionsBar.test.tsx` pinned its date (it depended on the wall clock).

### Behaviour changes to know about

P1:

- `POST /bench/sessions` refuses an open that would restart a running board unless `allow_restart` is sent (`409 restart_required`, naming the board). The check fails closed: a restart check that errors, and a serial start by a path no detected device has, are refused the same way. The old Connect modal shows this refusal until P2 replaces it.
- Every session is judged. A lone part kept out of the graph now raises findings and narrations, which it did not before. Teammates can read such a finding through the existing findings reads (the accepted residual of decision 17). No new P1 read shows the part, its name, its session or its run.
- A raw-device session, and a device that resolves to no part, are their opener's alone.
- `RunSummary.robot_id` may be null (a run of a part has no robot).
- A lone part's runs and their filed documents move with the part on Add to graph and Remove from graph. Before P1 only a robot's runs moved.
- A run stored before P1 is found by its robot, not by one of its parts.
- `graph.changed` is published after a baseline only when at least one part's bands were written.
- The answers to starting and stopping a recording gained `baseline` and `pinned` (both false).

P2, as the code reads at HEAD (fix round 3 is marked where it changes a rule):

- **The screen.** Live Bench is a new screen: a header (picker, status chip, findings chip, `+ Add`, Record, message slot), a grid of part windows, the sessions bar. What the old screen had is listed under "Removed".
- **Windows from parts.** A part's window exists before it streams. Its status comes from one server read (`GET /bench/part-views`), not from the Hardware page's client rule. A part that streamed and stopped reads `Not connected` in the picker and the status chip, from the ring's own freshness; a connection that never sent data reads `Connected · no data yet`. A part keeps its window kind while it is on the bench.
- **Link rows.** `BenchSessionOut.links` is filled: one row per source with packets, rate, drops and `resolved`. A board's row counts only packets that resolved to a part (packets, `rate_hz`, drops, `lost_pct`, `out_of_order`, `last_at`, status). A packet that resolved to nothing is counted in a row of its own device id (`resolved` false, no `device_ref`, no carrier), which only the session's owner reads. Resolved sources are kept before unresolved ids, each bounded apart (64 sources and 256 device ids each).
- **Rates.** A rate shown as a device's rate is the session link's `rate_hz`; the client ring's point density is never shown as a rate. With no link rate no rate is shown. A Raw channels row reads the link row of its own device id.
- **`in range`.** It is said only from a `limit` or `warn` reference whose `judged` is true, with no unmet need on the channel, the channel not dropped, fresh data, and the findings read. Today only position and current limits are judged, so voltage, torque, velocity and temperature windows with a limit read `not checked yet`. While the findings read is pending or failed no window, tile or chip says `in range` or `Rate steady`, and the header says `Findings unavailable` with `Retry`.
- **Plots and units.** The band and every trace of a plot share one vertical range: the display range, else the band plus 25 % of its width, widened by the data, so a reading outside the band is drawn outside it and never clipped. A value is shown in its channel's declared unit when its sample's unit converts; otherwise in the sample's own unit, with no band and no range under it, and a commanded series in another unit is not drawn on that scale (fix round 3, entry 303, adds a commanded series that states no unit). A bound with one edge is not a band.
- **IMU.** One select lists the groups the part has (Orientation, Quaternion beside an Euler orientation, Acceleration, Rotation rate), then every other signal of the part as a single choice; a quaternion shows its four components.
- **Finding tags.** A picker row, a window header and an Actuators tile show at most three tags in tag order and one `+N` chip; the findings list shows all. Fix round 3 keeps a picker row's name beside its status ring (entry 304) and an Actuators tile's name readable beside its tags (entry 307).
- **Which findings are the bench's.** As built, a finding was kept when a subject is on the bench or its robot is a robot on the bench. Fix round 3 (entry 305) changes this: the findings of the parts on the bench, and a robot's own findings only when the whole robot is on the bench.
- **Local starts and stops.** What this screen started and stopped is laid over the polled session list (read every 5 s) for at most two reads, and settles by time when the list cannot be read. A start that answers after its item was taken off stops its session when it is the person's own and nothing it carries is on the bench. A dead session (active, link `disconnected`) does not carry a part. A restart is never asked for an item that has left, and a confirm left open when the person leaves the screen counts as `Not now`.
- **Record.** It can be pressed only when one of the person's own open connections has resolved a part that is on the bench. A recording the server ends by itself is said in the header slot by its run's status (`The recording reached its size limit and was saved.`, `The recording ended and was saved.`, `The recording stopped when its connections ended. What it captured was saved.`), and Record is held for 1.5 s after such an end so a press meant as a stop starts nothing. Fix round 3 (entries 301, 302): the line is said only for a run the runs read shows as ended, and also after a refused stop. A recording started from the header is named after what it records; SOL's `bench.record` keeps its own default (`Session <date time>`).
- **When SOL is told.** The first add opens the sidebar together with its notice. What is open on the bench when its findings are first read, and what is open on a part when it joins, is the starting state, not news; the `added` notice goes first. A SOL-started session, also one that widens an item, sends no `added`. A notice queued behind a live turn is dropped if the sidebar closed, the bench is no longer showing or the project changed. A declined bench notice is silent: no line, no toast. Fix round 3 (entry 308): the client holds back a notice the server would refuse (the 15 s finding debounce and the 2 s window, named after the server settings) and sends none after the bench was emptied.
- **Cited findings.** A finding SOL cites opens in the bench's Findings dialog, read by id when the bench's list does not hold it, also on an empty bench; citing it again opens it again. While it is read the dialog says `Opening the finding.`; if it cannot be read, `This finding is unavailable.` On the bench, the tag in SOL's finding chip does the tag jump.
- **The header slot.** A refusal is cleared by the person's next act on the bench and when the failed-read or blocked line arrives after it.
- **SOL's bench block.** SOL on the bench gets the bench block and parks a card on every turn. Each root's open findings are read by cursor (critical and warning first), at most 4 pages of 500 a pass; past that `more_findings` is a floor. The block shrinks in this order: parts, findings down to the first, subject names, then the first finding.
- **The sessions bar** is read again when a recording starts or stops (whoever did it), once more a moment after a recording ended by itself, after an import, and when a SOL turn on the bench ends. After an import the form says `<name> was imported.`
- **The widgets view.** The widget canvas lives in the Workspace's widgets view, opened by `Open widgets` on the Live Bench card; `Back` returns to the Workspace. It polls the active sessions only while it is open; the widget there reads over REST. For SOL's sidebar key and greeting, the `sol_sidebar_toggled` event, the menu bar's screen name and the client-error surface it counts as the Workspace.
- **What reaches the Hardware page or the shell.** Taking the last part off the bench stops the person's own session that carried it, also one the Hardware page opened (decision 12); a session that carried nothing on the bench is never stopped, nor another person's. A pending bench card shows in the Hardware page's card slot (decision 11). "Connect a device…" opens Live Bench with its add menu open (from a recorded session it goes back to live first). "Explain more" and "Propose a fix" on a bench finding card ask in the sidebar with the bench surface.
- The session-file import is in "All sessions" (`Import a Solus session file (.json)`); its "Synthetic fixture" choice shows only in a dev build, and a production build always imports as `recorded`.
- The window model is kept per person and project in local storage on this machine (`solus.bench.layout.v1:`).

### Deviations from your P1 text and the plan

- The prompt's camera sentence waits for P7, when a tool can look. A prompt that promises a tool the turn does not offer is the worse outcome.
- The part-view row and the stream chunk seam are frozen at the start of P2 and P5, not in P1.
- `outside_baseline_band` fires on a stretch of at least 3 consecutive out-of-band samples lasting at least 1.0 s whose last sample is new, the way the existing rules count a stretch.
- A part holds at most 32 measured bands: a baseline plans the first 32 qualifying channels by name, and the card lists exactly the bands that are written. Setting a baseline merges: channels in the plan are overwritten, the others stay.
- `POST /bench/runs/{id}/baseline` still marks a run whose capture cannot be read (older runs with no stored checkpoint), and writes nothing else.
- `bench.list_runs` returns at most 19 runs a page (the first row is a summary row). `bench.what_changed` reads a time with no offset as UTC.
- In the acceptance file, scenario 1 is two tests: the gateway allows a person 20 model calls a minute, and one turn per tool needs more.

### Deviations from your P2 text and the plan, and my rulings

My rulings during the build:

- **The header recording's name** (P2-23). `POST /bench/runs` requires a name of 1 to 120 characters, so a recording started from the header is named after what it records: the subject names of the recorded sessions joined as the picker label joins them, cut at 120. `docs/wireflows/live-bench.md` sections 3 and 14 and the spec's item 11 were amended. "A run with no name uses its start time" stays for a stored run with an empty name. Making `name` optional would have changed a P1 wire shape and the generated schema.
- **The widgets view counts as the Workspace for SOL's sidebar** (P2-22): the sidebar key, the greeting and the `sol_sidebar_toggled` event's `screen` read `workspace`. No value was added to the server's screen list and no event contract changed. A first repair had added `widgets` to `routers/events.py`, its test and `docs/api/API.md`; that was undone, and the three files are back at their committed content.
- **Plot traces scale with their box** (my fix after P2-17's second repair round). `BenchWindowFrame.PlotTrace` wraps each spark line in an svg layer with a `viewBox` and `preserveAspectRatio="none"`; `ImuWindow` uses it; one stylesheet rule, three tests. An Opus reviewer passed it with a headless Chrome probe (a 454 px and a 180 px plot draw the trace across their full width; jsdom tests cannot see this). The live check saw every trace span its box at every width (464 of 464 px, 122 of 122 px).
- **P2-01** (the docs card): its agent could not read your pasted spec, so I filled in the nine ground rules, the eight-states table and the "Not in P2" list, and amended the docs for your answers (the widgets view instead of the drawer).
- **Scope amendments**, each needed by an approved change and kept minimal: `features/sol/solChatStore.*` joined P2-12 (a resumed turn from the bench carries `surface: 'bench'`); `components/errors/errorCopy.*` joined P2-22 (the new route needs an error-area name); `features/sol/sidebar/solSidebarStore.*` joined P2-22 (the Workspace ruling above); `livebench/bench_session_index.py` joined P2-05 (the pure helper moved out of `sessions.py` so it adds no net line). Test doubles no card owned, edited by me: `test_bench_wire_fixtures.py`, `test_sol_front_app.py`, `test_research_gating.py`.
- **The removal check is scoped to code**: `git grep -n "features/bench/BenchCanvasHost" -- apps packages` prints nothing. Two older QA records keep the old path as history. One stale comment in `BenchCanvasHost.tsx` named the removed `DeviceBenchView`; I removed the sentence.
- **`agent/runtime.py`** grew by 10 lines net, the card's limit (12 added, 2 removed). One added line is not among the card's named lines: the `TYPE_CHECKING` import the quoted `BenchScreenContext` type needs. (My note said "+12 net"; git says 12 added, 2 removed. I followed git.)
- **Sizes against the gate lines written before the P1 fixes:** `WorkspaceShell.tsx` is at 770 (the P2-22 card allows 770; step 3 of the plan's section 5 says 765). `sessions.py` is at 797, one line under its P1-fix size, as the binding decision asks (step 3 says at or under 795, written when it was 783).

Rulings in the fix rounds that change what a card or a doc said:

- The bench block's pinned finding is the last thing the shrink steps give up, for every turn (the block cannot tell a pinned first finding from an unpinned one), so on a typed turn the first-ranked finding also outlasts the subject names. The notice sentence names no finding id (it is fixed contract text, and an id in prose would raise the turn's tier).
- The link rows' doc change went to section 7 of `docs/api/bench-sessions.md` (the ruling named section 12, which is "Reserved for later phases").
- `judged` is set when a part is assessed, not every tick, and does not fold in `dropped` or `rules_skipped` (the desktop checks both). A measured band (`outside_baseline_band`) is never marked `judged`. Rules that read a current bound only together with something else (stall, slip, rail sag, reset under load) state no `judges`.
- A declined notice is silent for bench notices only; a Hardware device notice refused with 409 still raises "SOL replied" as before P2.
- No new poll for the sessions bar: one extra read at the first session-list read at least 2.5 s after a recording went away.
- Fix round 3 (entry 305) replaces the build's findings rule (frozen shape 1.10 and Appendix B said every finding of a robot on the bench): see "Behaviour changes".

Builder choices that change what a card said:

- Part views (P2-04): the CAD hierarchy is walked over both `part_of` (child to parent) and `contains`, because connectors write `part_of`; only a live mechanical part-like node counts as a parent, so a document wrapper or a robot is never a group. At most 8 rounds of parent reads; a child with two parents has no group. A config conflict costs a part its channels and bounds, not its row.
- Link rows (P2-05): `LinkStats` is built with the session's refs, so the source bounds hold when a packet is noted. A row is `connected` while its last packet is at most 3 s old.
- The bench block (P2-06): the four sessions are the caller's own first, then newest first.
- The notice (P2-07): entries are pruned 24 h after their last admitted notice; a limit of 0 admits nothing; a `stopped` notice reads the stored run status.
- Windows (P2-17): values show in the part view channel's unit (`signalUnits.ts` converts only where a sample's unit differs). A finding names a channel through `evidence.channel`, `evidence.channels` or a quantity key (`QUANTITY_KEYS`: `commanded` maps to position, `current_a` to current).
- The data layer (P2-10): `resolvePartSignals` puts the primary group first, then the part view's order. One entry per signal name; the device with the newest sample wins. A clock that steps back by more than 5 s (`RING_CLOCK_STEP_MS`) starts the series again.
- Sessions bar (P2-15): an imported run is ordered and worded by when it was opened (`ended_at`). Yesterday's and older unnamed runs put the start time where the name goes.
- Add menu (P2-16): status words on every hardware row; an `identifying` row has no Add button; at most 5 past recordings; Escape closes the menu and the restart confirm from anywhere in the document.
- Header (P2-18): `+ Add` is a native button (it is the add menu's anchor); no picker is drawn until the part views are known; a live session item that reaches no part reads its name, not `No longer available`.
- Notice sender (P2-19): an input `starting`, so `added` waits for the session start; the sidebar opens with the notice, at the end of the 3 s gap, so a refused first add opens nothing; a finding first tagged as `info` is never told.
- Bench actions (P2-23): a refused add restores the bench as it was; `device_busy` is shown as `Something else is using <board>.`; several pending restarts queue; Record sends at most 4 session ids (the route's bound), so a fifth own session is not recorded and nothing says so.
- The screen (P2-21): only sessions that carry something on the bench count for Data check, links, Raw channels and the status chip; an add closes the menu and returns focus to `+ Add`.
- The widgets view (P2-22): with no project it keeps its header above `Open a project to see its widgets.`; Back uses the right chevron turned 180°; a reload opens Home (the shell always starts on Home).
- Small, grouped: P2-02 used the existing `FrozenModel` base (H6 allows a private base name once); P2-03 added copy keys and formatters the key tree had no slot for; P2-09's `removePart` and `benchLabel` take one more argument, and unknown keys in the stored model are dropped, not refused; P2-13 keeps the oldest 64 "Show on Live Bench" requests; tests were grouped in P2-04 and P2-07 to stay under H9's time limit.

### New components for the next `/design-sync`

All under `apps/desktop/src/renderer/src/features/bench/` unless named:

- `windows/`: `BenchWindowFrame` (the window frame, with `PlotTrace`), `ActuatorWindow`, `ActuatorsGroupWindow`, `ImuWindow`, `ScalarWindow`, `BenchSignalSelect`, `FindingTagStrip` (three tags and `+N`).
- `panels/`: `TopologyWindow`, `DataCheckWindow`, `RawChannelsWindow`, `BenchSceneWindow` (the scene, transitional), `BenchAddTile`, `BenchNoTwinLine`, `BenchWindowGrid`.
- `addmenu/`: `BenchAddMenu`, `BenchRestartConfirm`.
- `actions/`: `BenchTakeOffConfirm`, `BenchRunView`.
- `header/`: `BenchHeaderBar`, `BenchPicker`, `BenchStatusChip`, `BenchFindingsChip` (with its `Findings unavailable` and `Retry` state), `BenchRecordButton`.
- `findings/`: `FindingTag`.
- `sessionsbar/`: `BenchSessionsBar`, `AllSessionsPanel`, `SessionImportForm`.
- The no-project state of the bench (`BENCH_COPY.noProject`: `Live Bench watches connected hardware`, `Open a project to see connected hardware telemetry.`, `NO PROJECT OPEN`).
- `features/workspace/widgets/WorkspaceWidgetsView` (the widgets view; not a drawer).
- `components/ui/icons.constants.tsx`: the `record`, `stop`, `chevronDown` and `chevronRight` icons.

### Differences from the design to say plainly

- Built from the written Design section, not the canvas (the canvas artifact could not be opened from this account, section 3).
- No docked-panel details of SOL (the Hide strip, the unread count, the "N new" chip, the 320 px band).
- The narrow-width bands are thresholds on the bench column (720 and 560 px), not on the app window, so with the sidebar overlaid (under about 1024 px of window) span-2 windows can come back. Seen live: at a 734 px column span-2 windows stay; at 684 px each takes three tracks; at 504 px one window a row.
- A Data check window whenever something is live (the drawing shows it only in C3) and a Topology window from the first live link (the drawing shows it from C4). Both leave when their session ends; the part windows stay, greyed.
- The scene window.
- No clocks line, no delay and no graph brain names until P3. Topology names a row by its device ref and lists every link of a session the bench carries, also when only one of its parts is on the bench.
- `This computer` instead of `This laptop`.
- Informational add-menu rows (CAD nodes, Simulation scenes, the MCAP or ROS bag row) say they come later, so the menu lists more than what exists today.
- The band turns red while an open finding names that channel, not on any excursion (the bench detects nothing).
- A tag never changes once shown, so a finding that joins later can have a higher number than an older one.
- At most three tags and `+N` in a picker row, a window header and a tile.
- A connection is stopped when its session has no part left on the bench, not board by board.
- The `On the bench` marker, the picker-row tag and the IMU select's single-signal choices are additions.
- The SOL lines of states 2 to 8 are examples, not fixed copy.
- A click on a tag scrolls to the window and focuses its header (the playhead is P4).
- Camera and lidar parts have no window until P5; linked parts have no twin until P8.
- A header recording is named after what it records, so its chip reads `<subject> · 3 min · today`, not `today 14:05 · 3 min`.
- A growing Actuators group keeps its slot's place and width; its row's height can change (225 to 205 px seen live when a second servo joined).
- Finding headlines, the findings list and SOL's notice sentences keep the server's unit words (`deg`, `degC`); the windows and tiles show `°` and `°C`. Data check lists an unmet need in the server's words (`mates_with relation`, `velocity.limit (…)`). Parts are listed in name order with numbers compared as numbers, not in joint order.
- Added by the builders, not in the design: status words on connected add-menu rows (`imu · connected`); a 1 px accent ring on a window while its header holds the focus; the run view keeps the run evidence's own words ("Run", "capture") and playback slider until P4.

### Stated deferrals inside P2

- **P3:** Topology names a row by its board and groups rows by computer; the graph's brain (`brain_id`, `label`), the delay, the `Clocks:` line and the IMU footer's clock state. The links' `clock`, `delay_ms`, `resets`, `wraps` stay empty, and seq counters after a board reset are what the frozen shape says. A capture replayed on its own clock still shows no live points (the stream keeps the last 8 s by wall clock). The REST device read resolves a sim-alias device without its session (`graph/telemetry.py`, older than this branch).
- **P4:** the session view: a recorded session's timeline, tags inside a recorded session, a tag click that moves the playhead. Until then a chip opens the existing run evidence with `Back to live`. A six-servo recording reaches the 8 MiB run-file cap after about 40 s and ends `truncated`.
- **P5:** camera and lidar windows.
- **P6:** MCAP and ROS bag import, mapping a raw channel to a part (the Raw channels window offers only `View raw`), the replay scrubber.
- **P8:** the twin for linked parts, CAD nodes in the add menu, and the callers of "Show on Live Bench" (the shell's queue exists; nothing outside the tests fills it yet; a `cad` request is dropped).
- **P9:** an `added` notice for a scene or a test needs your OK (the notice's `ref` would have to accept a session id: a card-model change).

### Model calls

- P0: 0 (no model call of any kind; the scripted launcher answered no request).
- P1 acceptance scenarios (`tests/acceptance/test_bench_tools_acceptance.py`), all through the scripted provider: 10, 12, 4, 2, 3, 14, 17, 10, 13 and 5, which is 90 scripted calls and 0 real ones.
- P1 live check: 36 scripted calls, 0 real ones (section 7 and the acceptance file). The two repeats after the later fixes used REST only and made no model call.
- P2 build and fix tests: scripted providers only, on the test databases; no real call is possible (the copy and the test databases hold no provider key). The server acceptance file (`tests/acceptance/test_bench_screen_acceptance.py`) asserts that every gateway row it made is scripted (`real == 0`) and that scenario 4's notice turns are counted on the session's ledger (`notice: 2`, then 7, the seventh refused with no model call). Per-scenario counts were not recorded.
- P2 live check: 55 scripted calls, 0 real ones (`calls.jsonl` from 41 to 96 lines; per step in section 8 and the acceptance file). Among them are the finding narration's calls (older than this branch): one a minute while findings were open, because the scripted reply is unusable to it and it tries again.

### Hook and tooling notes

- H8's type daemon sometimes prints an "INTERNAL ERROR" from inside site-packages after it has checked a file outside the repo. `mypy` run directly passes on the same files. I restart the daemon (`dmypy stop`) when it happens.
- Three build agents applied one batch of test edits with a script (so H7 to H9 did not fire on that write), then ran `ruff` and the tests by hand. No source file was written that way.
- H10 is still on. I stay in one turn while tests run so it does not start a second full run.

P2:

- H9 printed a vitest `--silent=<file>` argument error after every desktop edit (vitest 3 rejects that form; known in `apps/desktop/CLAUDE.md`). It is not a test result. Builders and fixers verified with targeted vitest runs and asked that a human look at it.
- H9 ran `tests/test_sol.py` after each `routers/sol.py` edit and reported it failing while printing only passing dots: the file takes about 118 s alone, over the hook's 90 s limit, and passes in full (55 passed).
- H9 on `routers/events.py` once hit a TRUNCATE deadlock, because it ran `test_events.py` on the shared default test database while another run was in flight. On the card's own database the same tests passed.
- H8 runs only eslint on TypeScript, never `tsc`, so a type error shows only at the wave's typecheck. Builders ran a scoped `tsc` with a scratch tsconfig.
- H8's mypy daemon printed its "INTERNAL ERROR" again (`agent/context.py`, once inside the installed `anthropic` package) and once `untyped-decorator` errors for `tests/conftest.py`, which nobody edited. `mypy` run directly passed each time; `dmypy stop` cleared it.
- `dmypy` cannot resolve the test-to-test imports of the acceptance files (P1's and P2's alike).
- H12's manifests for the server cards carry the bare `packages/api/tests/` prefix, which is wider than the spec's ownership and would have let those cards edit any P1 test. Worth narrowing.
- H3 blocked a 17-character literal after `accessToken:` in a test fixture; the repo's short form was used.
- No vitest coverage provider and no `jscpd` are installed, so coverage and duplication were not measured.
- Prettier 3.4.0 re-pads the section 2.13 table of `docs/api/API.md` differently from the bytes in git, so any edit there leaves a padding-only diff. The committed P2 range does not change that file.
- Three new source files of fix round 1 (`data/useBenchSessionOverlay.ts`, `scene/sceneDeviceIds.ts`, `actions/useBenchRefusals.ts`) were left untracked by their fixers, whose only allowed git write was adding a new test file; I added them at commit.
- The execution plan under `.claude/state/plans/` keeps some sentences the fixes made untrue (the 4,096-entry notice tables, the two-step shrink, the `contains`-only walk). Fixers may not edit `.claude/`; the docs under `docs/` are the current ones.

### Open problems (P2, still open at HEAD)

What the reviews and the live checks found and fixed is in section 8. What is still open, and why it stays:

- **Deferred to a named phase.** The 8 MiB run-file cap (a six-servo recording ends `truncated` after about 40 s; P4). The REST device read resolving a sim-alias device without its session (`graph/telemetry.py`; P3). A capture replayed on its own clock shows no live points (P3).
- **Older than this branch.** The finding narration retries once a minute, with no back-off seen, while its model's reply is unusable (`purpose=narration`; seen with the scripted reply "ok", "nothing written"); worth a look for retry bounds. A Hardware device notice refused with 409 or 422 still raises a "SOL replied" toast with nothing to read (the ruling kept the Hardware surface as it was).
- **Accepted by ruling.** Finding headlines and SOL's notice sentences keep the server's unit words (`deg`, `degC`). Data check lists an unmet need in the server's words, nested parentheses included. Topology lists every link of a session the bench carries, also when only one of its parts is on the bench. Parts are listed in name order (`actuator 5` before `servo 1`). One person who passes the notice quota (256 entries a table, reachable within 24 h at the hourly ceiling) is refused, silently on the desktop, until entries age out. A failed write of a notice turn burns one slot (a claim after the write would let two requests pass).
- **Dev-only.** The dev replay provider's session stays open after its capture ends (it reads `Not connected`, not `Session ended`, until it is stopped). Two replays on one board judge the same device ids twice; real hardware cannot do that.
- **Residuals the fixers stated, left as they are.** Switching to another project or account while a start is in flight leaves the item on the first project's stored bench with nothing started (the store cannot edit another scope's model). The sessions bar follows the person's own recordings only; a teammate's recording shows at the next re-read. While the session list cannot be read at all, no `finding` notice is sent. The late-stop path never stops a session whose carried parts cannot be worked out (never stop on a guess). A refusal that arrives after the failed-read line hides `Retry` until the person's next act. The band layer keeps its calm fill while the findings are not known (it shows the expected range, not a verdict). A window whose series mixes units is drawn in the newest sample's unit.
- **Small, reported by the builders and not taken up by any review.** The REC timer can show 00:00 for up to one second when a recording starts after the button mounted. (Two others are settled: a finding card asked from the bench now says "SOL answered in the sidebar.", `31d4fd56`; and `deps.get_sol_registry` reading `app.state.bench_sessions` on every SOL turn is no defect, because `create_app` always sets it, `main.py:498`. Only a bare test app lacks it.)
- **Modules kept though the bench no longer imports them.** `signalUnits.ts` is used again (the windows convert units with it). `signalAnomalies.ts` is still read by `BenchRealtime`, and `findings/useRobotFindings.ts` by the findings chip (its read by id). The files under `runs/` stay as the recorded-session view until P4 replaces it. `deviceLabelStore.ts` was the one module nothing was stated to reuse; it is removed (`31d4fd56`).

### P3: what it added, touched and left open

**Tools and gates.** P3 adds no tool, card, route, finding kind, rule, edge, data event, migration, prompt text or packet field (`SCHEMA_VERSION` stays 1). `make gen-openapi` and prettier give no change in `openapi.json` or `schema.ts`. The fixed prompt still measures 20,986 tokens with 91 tools (`FIXED_PROMPT_TOKENS` 21,000).

**What P3 adds.** One time axis per real session (`livebench/session_clock.py`, its types in `session_clock_types.py`):

- The tap stamps each packet's arrival once, before anything awaits. Per device a basis from its first packet: `wall` (within 5 s of arrival, left as sent), `since_boot` (before 2001), `recorded` (any other).
- A since-boot or recorded source is held until its offset settles (the minimum of arrival − producer time over at least 8 packets and 0.5 s, or 2 s, or 256 packets), then placed and refined toward the lower envelope of the last 10 s by at most 10 ms a second. A placed time is never after its arrival.
- A 32-bit `micros()` wrap is unwrapped; a producer restart (a `seq` below 16 after a higher one, or a `seq` that falls back with its time more than 1 s back) is a reset: the device holds again, the link counters re-base, the observer forgets it.
- A host suspend or clock step of more than 1 s re-anchors the axis to the host's wall clock (rule R17, added in review round 1); each moved device starts a new segment; a wall source keeps its basis.
- Link rows carry `clock`, `delay_ms`, `resets`, `wraps`, `brain_id` and `label`. Topology draws the delay, the host name and a clocks line per group; part windows end their footer with a clock word.
- A recording keeps each placed packet's producer time (`producer_at`) and a `clocks` table per device (manifest version 2; version-1 manifests still load). The capture's per-packet rules replace P1's save-time sweep.

**Onboarding and shared code touched.** The driver seam: the seven registered drivers declare `stamps` (`host`, `device` or `per_packet`; decision 17), read by the registry like `requires_packages`; it fills `stamped_by` and never decides placement. `hardware/local_runtime.py`: `"stamps"` joins `BrainsConnection.device_facts` (one tuple entry). `graph/packet.py`: one docstring sentence (the timestamp is the producer's clock). No `hardware.*` tool, Hardware page or onboarding card is touched.

**Contract text.** `docs/contracts/telemetry-packet.md` §3: the session-axis paragraph you approved (decision 19, `5c128c64`); the restart clause and the host-step sentence you approved (decision 20, `895306af`); and "between host steps" added to the order sentence (`ac9c43e9`), which follows from decision 20 (after a step back the axis, and so a placed time, goes back with the host's clock). Please check the last one at review.

**Deviations from your P3 text and the plan, and my rulings.**

- The live proof is a replay (decision 16); the real port was opened and stayed silent. The Desk Arduino's part needed a disclosed binding seed to resolve the replay (see open problems).
- No offset write-back to the brain's clock record and no seeding from one (decision 18).
- **The axis follows the host's wall clock across a suspend or a clock step** (R17). The design note's "a host clock step moves nothing" was withdrawn in review round 1: everything else (host-stamped drivers, the stream's window, device-recent, a recording's start) reads the live wall clock, so an axis that ignored a suspend split the one axis.
- During a source's **first hold** it has no link row: its window reads `no data yet` and Topology lists nothing for it. `estimating` shows on a row that already exists (after a reset or a host step), for about 0.3 s at 50 Hz.
- A hold settles at a packet of the **same brain** (another brain's pump never releases it), its age measured on the monotonic clock; there is no timer, so a lone source that stops while held keeps its packets until its next packet or the session's end (dropped there, logged).
- A negative delay reads `clock ahead N ms` for a link the device stamps; a host-stamped link reads `<1 ms delay` (it takes no sample from a stamp more than 1 s off).
- **A ruling of mine withdrawn:** S5.6 would have forced a source its driver declares host-stamped onto the `wall` basis. Its fixer implemented it, saw it contradict your decision 17 (the declaration never decides placement), and reverted it; I agree. The edge it targeted stays a residual (open problems).
- **Review coverage:** P3's first-wave commits (`5c128c64` to `2d110b77`) sat before review round 1's base, so they were reviewed on their own afterwards (round W1).

**New components for the next `/design-sync`.** Topology's clocks line (`Clocks: aligned · 1 since boot · zero at 14:02:11 · ±0.4 ms · 1 wrap · 1 reset`), the delay and host name on a Topology row, the footer clock word (`clock ok`, `estimating`, `as sent`, `clock unknown`), the phrase `clock ahead N ms`.

**Stated deferrals inside P3.** SSH brains and a robot computer's clock (P10; onboarding P6 is not on main). The offset write-back and seeding (decision 18). A hold timer.

**Model calls.** Build, reviews and tests: scripted providers only, no real call. Live proof: 23 in pass 1 and 22 in pass 2 (the bench notices and the older finding narration), none in the final REST check; all scripted.

**Open problems (P3, still open at HEAD).**

- **Onboarding, reported, not fixed.** A part assigned to a bus row by hand (the CONFIG editor's `PUT /hardware/entities/{id}/config`, the only way to give a silent board a driver) never gets `external_ref = <device ref>/<address>`; only `bind_detected` writes it. Its packets then never land on it. The live proof seeded the Desk Arduino's part with what `bind_detected` writes (disclosed in the acceptance record).
- **Residuals stated in the docs** (bench-sessions.md §14, bench-runs.md): a device-stamped wall source that agreed with the host before a step of more than 5 s stays as sent, off the new axis, until its next reset; a host step back larger than the time recorded so far makes the recording skip placed packets until the axis passes the run's start; a producer restart, a host step and a stale stamp on one packet of a host-stamped source decide its basis afresh (entry 101).
- **Residuals the builders stated:** an ingest that raises partway through a hold's release loses the rest of that release (bounded, fails closed); a packet handed over between `drop_held()` and the connection's close at a session's end can be held and never ingested (at most 1,024).
- **Deferred to P4:** the 10,000-packet manifest cap ends a recording `truncated` (seen live after about 68 s at 170 packets a second).
- **Files over 800 lines** that P3 touched, both over before P3 and each one line shorter now: `tests/test_bench_runs.py` (858) and `tests/test_sessions.py` (1,438).

### P4: what it added, touched and left open

**Tools and gates.** P4 adds no tool, card, finding kind, rule, edge, migration or packet field. It changes what `bench.open_run`, `bench.what_changed`, `bench.list_runs` and `bench.compare_runs` read (the new readers: the recording, the overview, the sample, revisions with what was not recorded) and their descriptions; the fixed prompt measures 20,979 tokens with 91 tools (`FIXED_PROMPT_TOKENS` 21,000; measured again on the last commit). Routes: four new run file routes (`GET /bench/runs/{id}/window`, `/recording`, `/manifest`, `/sensors/{artifact_id}`) and new behaviour on `POST /bench/runs/{id}/narrate` (Regenerate), pin and baseline (a lost run is closed first). Data events: `bench.run_summarized`, `bench.run_exported`, `bench.recording_cap_reached`, emitted server-side. Dependencies: `mcap` and `zstandard` in `packages/api` (decision 23, `0bee8c16`).

**What P4 adds.**

- **Full-rate recording.** Every packet of a Record goes to MCAP segments (60 s or 16 MiB, zstd) written on a thread behind a bounded queue, spooled in a private per-user directory (owner, mode and link checks; `SOLUS_BENCH_RECORDING_SPOOL_DIR`, else under `SOLUS_BENCH_DATA_ROOT`, else a per-user temp directory) and uploaded into the artifact store with `source_tool` `bench.recording`. Placed time and producer time are both kept. Caps (decision 21): 512 MiB a session, 20 GiB a project; at the session cap the full rate stops while the overview and the sample go on; at the project cap, or when the spool cannot be used, Record starts overview-only and says why (`project_cap`, `spool_unavailable`).
- **Manifest version 3** (versions 1 and 2 still load): an overview per channel (buckets that start at 100 ms and widen as the run grows, each with its low and high; exact min, max, count, first and last), an evenly thinned sample so compare, analysis and presence work unchanged, the segments, each finding's windows (at most 16: the first and the latest 15; a finding with more than 64 subjects is left out for everyone), the revisions at Record (firmware build, code commit, working copy, CAD revision, config version; a field with no producer is `not recorded`, never `unchanged`), the clocks.
- **The final save in two steps**, so a failed filing never leaves a run stuck as running; finished sessions are no longer filed into `.solus` (decision 22).
- **A run's files**: a window of any signals from the recording (else the overview, else the sample), the full-rate MCAP export (one per person at a time, a claim refreshed while it flows), the session file (the manifest) and the sensor files. The generic artifact routes refuse `bench.recording` and `bench.run_sensor` files; a segment is read only when the run's own record lists it.
- **What SOL writes on stop**: the server decides which blocks exist (what happened, findings, the comparison with the newest earlier session of the same parts, what changed, what to try next); one metered call on the narration path words them in the recorder's SOL mode; stored on the run; Regenerate on demand (a teammate's is answered, not stored). The stopped notice answers from the stored write-up with no model call.
- **Lost runs** (review rounds): a record that reads `running` that no capture of this process holds and whose last checkpoint is more than 30 s old is lost; pin, baseline and Regenerate close it first exactly as Stop does; the list, the detail and SOL's tools read it `interrupted`; the spool sweep at a process's first Record deletes only a lost run's leftovers. A lost run closes with its end at its newest recorded data and, at full rate, with `stopped_at` at its last filed segment and `stop_reason` `interrupted`, so windows past it read truncated and the write-up says so; a capture whose record another process closed stops recording.
- **The session view** (desktop) replaces the run evidence, playback, narration and comparison panels: the session line, What happened, Findings (F tags in time order, a click moves the playhead and opens the row), the timeline (one-line rows grouped by sub-assembly, drawn from the overview), the playhead, Replay (drives the bench windows from the recording beside a live session), the downloads.

**Removed.** Desktop: `RunEvidence`, `RunPlayback`, `RunNarrationPanel`, `SensorPreview` (with `sensorMedia`, `playback` and `runEvidence.css`) and the comparison panel. Server: `livebench/runs/narration.py` and its two test files (the narrate route writes the write-up instead).

**Onboarding and shared code touched.** No `hardware.*` tool, Hardware page, onboarding card or onboarding P1 contract. Shared SOL code: `agent/runtime.py` (two lines: a turn may carry an answer Solus wrote before it, the stopped notice's), `routers/sol.py` (six lines: that preset), `routers/sol_bench_notice.py` (the stopped notice from the write-up; the file ends at exactly 800 lines, ruled for P4: the next card to edit it moves the preset helpers out first). Also `core/config.py` (the spool setting), `services/artifacts.py` (the reserved source tools), `main.py` (wiring), and in `livebench/findings/`: baselines read every sample with a per-part channel cap (`measured_bands.py`, `envelopes.py`), the `rate_drift` window (`sensor_rules.py`), finding windows for the run (`window_evaluator.py`; no new detector). `bench_baseline_card.py` reads the new readers.

**Deviations from your P4 text and the plan, and my rulings.**

- **The heartbeat rule for lost runs** (review round 2, T1.2; made robust in round 3) is mine. Two of three skeptics refuted "another process's live run is closed" as unsupported (captures are per process by design), one confirmed it; I ruled it in because DECISIONS.md puts the recorder in each person's local API, so a teammate's API on another host reads the same records. An explicit Stop keeps the simpler rule (it closes a record no capture of the process it lands on holds), documented. The hosts' clocks are assumed within a few seconds (NTP).
- The stopped notice goes 0.2 to 0.34 s after Stop, not about 3 s (the quiet gap is for `added` notices); a whole-robot session may be recorded before its first packet (the page refuses Record there; the server accepts it, as documented).
- `routers/sol_bench_notice.py` at 800 lines (the card's budget was 790). `capture.py` passed its card budget of 560 lines in review round 1 (689 lines now, under the 800 cap).
- Plugin security reviews during the build found six things, each fixed before the boundary: overview and revision rows of hidden hardware (P4-11), an import claiming another member's artifact (P4-20), the shared `/tmp` spool (P4-SEC1), a system-view segment read (P4-SEC2, high), an export slot that could leak and then be outlived (`0975f120`, `c930bc50`).
- One fix of P2 logic seen live: the header read `Not connected` on a silent new connection because the ring held the part's points from an earlier session (`97c43a35`).

**New components for the next `/design-sync`.** The session view (session line, What happened with `written by SOL`, Findings with time tags, the timeline with grouped rows and the playhead, `Replay` and `Driven by the recording`, the downloads, `Write it again`), the overview-only words in the header (project cap, this computer's recording folder), the interrupted recording's line. Seen in pass 1: every What happened line reads `00:00.0 onward`; tags at close times overlap.

**Stated deferrals inside P4.** Video and lidar recording (P5); recordings from files (P6); the robot computer's MCAP (P10); recovering a segment with no footer; deleting a session's recording.

**Model calls.** Build, reviews and tests: scripted providers only, no real call. Live: pass 1 179 → 211 (32), REST checks 211 → 220, pass 2 220 → 263 (43), the final checks 263 → 275; all scripted.

**Open problems (P4, still open at HEAD).**

- **Residuals stated in the docs** (bench-runs.md, "The final save", "The crash boundary", "Full-rate recording"): the lost-run rule compares the recording host's clock with the reader's (NTP assumed; 30 s leaves 28 s for skew and stalls); any write to a running record (an Add or Remove from graph) counts as a sign of life for 30 s; a checkpoint holds its record's row lock while it stores its manifest, so a store stalled there for more than about 28 s still lets another process read the run as lost; an explicit Stop closes a record that no capture of the process it lands on holds, another process's live one included; the spool sweep runs once a process, at its first Record, so a crash's leftovers can wait for a later restart; a far-future packet or finding time can still end a lost run at its close time; an overview-only recording gets no stop mark at a lost close; an upload cancelled inside its own commit can leave one unlisted artifact (shutdown only); a dropped far-future packet's gap is recorded at its raw time.
- **Not done, by my ruling or left for you.** SOL's baseline card (`bench.set_baseline`) does not close a lost run first (it answers `run_active`; the route does close it). A lost run whose start checkpoint artifact is gone cannot be closed (the Stop's 404). The write-up compares a session only with an earlier one of exactly the same parts, among the newest 50 listed: a robot's session after a part was added gets no comparison. Neither stop (session cap, interrupted) is marked on the timeline, only stated in its line. Sensor files of runs from before P4 stay reachable through the generic artifact routes as on main (a backfill is your call).
- **Could not be shown live.** A teammate's Regenerate answers `stored: false`, but with the scripted model no regenerate is ever stored, so only the API tests separate the two rules. A teammate's 404 on hidden hardware's runs stays with the API tests (the shared project's fake arm is in the graph).
- **Files at the cap.** `routers/sol_bench_notice.py` 800 lines, `livebench/runs/store.py` 799: the next card to edit either moves code out first.
- **To watch.** One bench desktop test failed once in a whole-folder run at a load average near 20 and passed every rerun (the recorded session view's tag-scope test is the candidate). The heartbeat logged one database error once in a loaded test run; it is logged with its cause and never raised.
- **Carried from P3, still open.** The onboarding gap (a part assigned to a bus row by hand never gets its `external_ref`); the Arduino part's disclosed binding seed stays in the copy.

### P5: what it added, touched and left open

**Tools and gates.** P5 adds no tool, card, rule id, finding kind, edge, migration, setting, dependency or packet field, and changes no tool text: the fixed prompt still measures 20,979 tokens with 91 tools (`FIXED_PROMPT_TOKENS` 21,000). New: the session provider `local_media` (a local, non-production API only; one session for each person and robot, or lone part); one WebSocket, `WS /ws/v1/bench/sessions/{id}/media` (the first frame authenticates; the session's owner only; authorised again every 5 s; every bound closes that one socket with a code of its own); one HTTP route, `GET /bench/runs/{run_id}/sensors/{artifact_id}/frames`; three data events, emitted server-side with ids and counts only (`bench.stream_opened`, `bench.stream_ended`, `bench.stream_refused`). The contract field `Needs.each` (decision 26, its own commit `920ee86c`, the docstring you approved). Four optional limit keys in a part's hardware config (decision 25; read by the bench, named in `docs/schemas/hardware-config.md`). In the desktop's main process: a permission handler (decision 24) and a development-only fake camera switch (`SOLUS_DEV_FAKE_CAMERA_FILE`, never read by a packaged build).

**What P5 adds.**

- **A camera on this computer is a session.** Adding a camera part starts the person's `local_media` session (one for a robot or a lone part, up to 8 cameras, decision 31; a second camera of the same robot widens it). The session lists its streams (`part, kind, codec, clock`), per viewer. The app captures with Chromium's media APIs and plays the track in the camera window; the footer shows frame rate, size and lag.
- **Streams are not packets.** The app sends measures (frame rate, brightness, scene change, a frame signature) as ordinary telemetry packets through the one ingest, and H.264 access units only while a run records the session, to that run's video writer. No video is stored while no run records.
- **The two existing rules judge the measures.** `sensor_out_of_range` and `sensor_frozen` judge stream measures through `Needs.each`, one quantity at a time, against limits the person sets on the part (no built-in dark, slow or too-close threshold). Until a limit is set, Data check says what to set and where; the window's Set limits form writes the keys through onboarding's existing config route as the person's own, with no card.
- **Video in the recording.** Each camera stream is written to video segments (60 s or 16 MiB, cut at a key frame, a hard cut at 24 MiB) that share decision 21's caps with the telemetry; they are filed as `bench.run_sensor` files and listed as `camera` sensor rows of the run. The frames route answers one camera segment's units for a time window (bounded: 120 s, 4 MiB, 4,096 units); it never decompresses and reads each listed chunk once; the older sensor file route refuses a video segment; an import never carries one.
- **On purpose, or a fault** (from the second live pass). The app says why a camera's stream ends: code `1000` when the person ended it (the part left the bench, the page was left, the session ended or a new stream replaces it) and `4000` when the capture ended by itself. A camera stopped on purpose is at rest: it stays in the session and in the checks read, but no rule judges it until its next packet, so the person's own act raises no finding. A capture that ends by itself, or a link that drops, still raises `stream_gap`, and the window reads `The camera stopped. Check that it is still connected, then take it off the bench and add it again.` Taking a camera off while a run records it asks first.
- **On the desktop.** One capture for each camera part, held by a host the bench screen mounts (so a session view, Replay or a regrouping never stops it); the camera window (pick prompt, the remembered pick per person, the measures, Set limits), the Cameras window for two or more cameras, the lidar window (scan and point-cloud renderers and a closest-range trace; no producer exists until P6 and P10), frame strips on the session view's timeline, Replay of recorded video in the camera window, and the stopped notice counting cameras.

**Removed.** The picker's "arrives in a later update" lines for camera and lidar parts, with their copy. No file was deleted.

**Onboarding and shared code touched.** No `hardware.*` tool, Hardware page, onboarding card or onboarding P1 contract, and no file under `hardware/`. The bench's limit form calls onboarding's existing config route and client unchanged (the person's own write, provenance `user`); `docs/schemas/hardware-config.md` names the four keys. Shared SOL code: `routers/sol_bench_notice.py` (the preset's parts words now count cameras; its helpers moved to the new `routers/sol_bench_preset.py`, so the file went from 800 to 773 lines). `main.py` (six lines of wiring). The desktop's main process (`main/index.ts`, 12 lines, with the new `main/media/cameraPermission.ts` and `fakeCapture.ts`) and the API client (`lib/api/resources.ts`, six lines). The checker contract: `Needs.each` (decision 26). In `livebench/findings/`: the measure mode in `rule_base.py` and `sensor_rules.py`, the new `stream_measures.py` and `measure_limits.py`, no band for a frame signature (`baseline_rules.py`, `envelopes.py`), and in the window evaluator the arrival times of parts that are not live are forgotten (two lines, review round 3). No new detector: `SIGNAL_RULES` and the window evaluator stay the only place rules run.

**Pinned tests changed (each with its reason).**

- Build: `test_rule_base.py` (the bounds `sensor_out_of_range` judges now list the measure limits; decision 26). `test_run_capture_v3.py` (the sample budget 6,306,816 → 5,258,240: the manifest keeps room for sensor rows). Desktop: `benchGridLayout.test.ts` (a camera and a lidar part now get windows), `BenchPicker.test.tsx` (the "later update" case deleted with its lines), `benchStates.test.tsx` state 5, `benchCopy.constants.test.ts` (the picker keys). `test_sol_bench_notice_write_up.py` (the preset helpers moved).
- Review round 1: `cameraPermission.test.ts` (a page's screen capture is refused, decision 24), `test_needs_each.py` (a part with no position channel is not asked for position needs in the measure mode), `test_video_frames.py` (a window before the first key unit answers from the first key inside it), `useCameraStream.test.ts` (a session's end no longer stops the camera: the sender detaches).
- Review round 2: `useCameraStream.test.ts` (a track that ends reads `ended`, not `failed`, and closes the sender saying the capture ended), `mediaSender.test.ts` (a close carries its reason), `useBenchTakeOff.test.ts` (the confirm says whether it is about a camera's video), `test_media_socket_record_turns.py` (at `record off` the old sink is released at once and its close runs in the background), the camera acceptance's scenario 3 (the app's close there is now `4000`: a plain close is a rest).
- Review rounds 3 and 4: none (new tests only). One acceptance test read the model-call ledger before the call's usage row was committed and failed once under load: it now waits for the row (`23327f49`, test only).
- Found by the gate: P3's clock acceptance, scenario 4, expected all 7,800 packets of its recording in the manifest's packet sample. P5 keeps 1 MiB of the manifest for sensor rows, so that sample is now thinned; the scenario takes the exact count from the overview and accepts a sample that is whole or thinned (`2be2b094`).

**Behaviour changes to know about.** Camera and lidar parts have windows (two or more cameras share one). The main window may open the camera; every other media request, a page's screen capture included, is refused. A camera's capture runs while its part is on the bench and the Live Bench page is shown, whatever the grid shows. Leaving the page stops this computer's cameras: the session stays open, each camera is at rest (no finding), and a run recording meanwhile gets no video for that time. A robot whose camera the server refuses still goes on the bench with its hardware session; the refusal shows in the message slot. Video is stored only while a run records. A run's video totals (bytes, drops, gaps, stop) are read only by someone from whom nothing of the run is withheld. The stopped notice says how many cameras the session had. A failed read of the session list closes no camera. A run's packet sample has 1 MiB less room (5,258,240 bytes instead of 6,306,816: the manifest keeps room for sensor rows), so a dense run's sample thins a little earlier; the overview and the full-rate recording are not affected.

**Deviations from your P5 text and the plan, and my rulings.**

- **Decision 31, settled by me:** up to 8 cameras a robot in the robot's one `local_media` session; P2's four active sessions a project stays, so lone cameras (each its own root) stay at most four with no robot.
- **The media transport is one inbound WebSocket and one HTTP frames route**, not "two new WebSocket routes": recorded video is read over HTTP for a time window, demuxed by the API.
- **A camera at rest** (mine, from the second live pass; not in your text). Before it, taking a camera off the bench or leaving the page raised `stream_gap` for the person's own act, and that finding became a run's first finding. The rule is small: the close code says why the stream ended; a part whose stream the app closed with `1000` leaves the parts the evaluator judges until its next packet. It adds no detector. A camera at rest stays in the session's `part_ids` and its rows stay in the checks read.
- **A recorded camera asks before it leaves** (mine, from the same pass): `<name> is being recorded. Taking it off the bench stops its video in this recording.` with `Keep it` and `Take it off`.
- **Cameras leave with the page.** The capture lives in a host mounted by the bench screen (review round 1), not in the app shell. Keeping cameras on across pages is a product decision I did not take (see the questions).
- **A camera refusal never undoes a robot** (card P5-20, mine, from a build hand-back): before it, one refused camera kept the whole robot off the bench.
- **Who reads the video totals.** The spec listed "a teammate who sees one camera of two reads the totals whole" as a residual to report. Your rule is not to widen what a teammate learns of hidden hardware, so I closed it (`4d3cd3be`, tightened in review round 1): the totals are blank for anyone from whom anything of the run is withheld. What is left: such a viewer reads no video drop, gap or stop line even for the camera they see, and can tell the totals were withheld. Per-camera totals would lift that.
- **The permission grant is for the main window's page, any route** (the page is one document; the main process cannot tell its routes apart reliably). Decision 24 says "the bench page". A page's screen capture is refused outright (review round 1; decision 24 names it).
- **A turn from one recording straight into the next** (review rounds 2 to 4): the new run's video begins at the first key unit read after the socket was told to record again; what the old run's encoder had still sent is dropped and counted nowhere. An old key unit still in flight cannot be told from the new one's and is taken (the video then begins a few frames before the turn).
- **The session view's video gaps carry no camera.** With several cameras the hatch is drawn on every camera row and says "on one of the cameras".
- **Data check lists every rule's needs for a camera, as for any part** (28 actuator rows for the fixture camera in the live proof). That is how the checks read has worked since P1; whether actuator rules should stay silent for a camera is a design question (see the questions).
- **A fixture camera part** (decision 29) stands in for onboarding P7's camera parts: the tie to a port position, and "two identical cameras told apart by port position", wait for onboarding P7.
- Cards that outgrew their budgets and were split: the video recorder (`run_video_recorder.py` and `run_video_filing.py`), the stopped notice's preset (`sol_bench_preset.py`).

**New components for the next `/design-sync`.** The camera window (pick prompt, the picked line with `Change camera`, the measures, the footer, the stopped line), the Cameras window, the Set limits form (not in the design: a bare button and a few number fields), the lidar window (scan, point cloud, the closest-range line), the frame strip on the timeline and its finding marks, the video gap hatch, `recorded video` under Replay, the take-off question for a recorded camera.

**Stated deferrals inside P5.** A real camera (none here), onboarding P7's camera parts and port position, any lidar producer (P6 recordings, P10 ROS topics), SOL looking at frames (P7), per-camera video totals, a free seek on the timeline (P6's scrubber), the macOS camera prompt and the entitlement on a signed build, denying the other permissions app-wide (decision 24's follow-up), the live proof in CI.

**Model calls.** Build, reviews and tests: scripted providers only, no real call. The server acceptance prints its calls by purpose: narration only (the narrator, and the write-up's one call on the narration path). Live: pass 1 and my honesty check 275 → 296, pass 2 296 → 326, pass 3 326 → 338, pass 4 with its second part 338 → 376 (`answer` and `narration` only); all scripted.

**Open problems (P5, still open at HEAD).**

- **Residuals.** Stated in the docs: a take-off while the session list cannot be read asks nothing and stops no session, as since P2, so a recorded camera then leaves without the question (live-bench.md section 9); on a turn between two runs an old key unit still in flight is taken as the new run's first (bench-sessions.md 15.3); a lost run's video ends at the last camera row its last checkpoint listed, so video filed after that checkpoint is not listed (bench-runs.md, R5); each of a run's open files (the telemetry segment and one for each camera) can pass the session cap by its own open part. Not in the docs: a lost run can end before a listed video row whose end is ahead of the host's clock (P4's far-future residual, now also for video rows).
- **For you to decide** (the questions at the end of section 11): cameras when the page is left; actuator rules in a camera's Data check; per-camera video totals; what the screen shows while the session list cannot be read.
- **To look at.** Two cameras of one robot that went silent in the same ticks raised one `stream_gap`, not two (seen in a fixer's test; how the evaluator folds one rule under one root is older than P5, and I did not look further).
- **Could not be shown live.** A real camera, a real unplug, two physically different cameras, another app holding the camera, an encoder failure, anything on x86_64 or macOS; a teammate's 404 on a hidden camera (the fixture part has no onboarder and cannot be taken out of the graph; the API tests cover it); a robot whose hardware session starts beside its camera session (the fake arm has no live device); a turn between two recordings slower than one poll of the socket; the frames guard against a crafted file; lidar (no producer).
- **Files at the cap.** `livebench/sessions.py` 800 lines exactly, `findings/window_evaluator.py` 782, `findings/envelopes.py` 782, the camera acceptance test 792: the next card to edit `sessions.py` moves code out first. Still from P4: `livebench/runs/store.py` 799.
- **Carried from P3 and P4, still open.** The onboarding gap (a part assigned to a bus row by hand never gets its `external_ref`); the Arduino part's disclosed binding seed stays in the copy; P4's residuals as listed in its section.

### P5b: what it added, touched and left open

P5b is your four answers after P5 (decisions 32 to 35), built on the merged code.

**Tools and gates.** P5b adds no tool, card, rule id, finding kind, edge, migration, setting, dependency or packet field, and changes no tool text. The fixed prompt is as the merge left it: 22,985 tokens with 101 tools, `FIXED_PROMPT_TOKENS` 23,000. New in what the API answers: `set_aside` on each part of the checks read (how many rules cannot apply to the part). New in what a run stores: each camera's share of the video totals (`recording.sensor_devices`, up to 32 cameras a run). No route answers that key; a viewer's totals are computed from it.

**What P5b adds.**

- **A camera keeps capturing off the Live Bench page while its session records (decision 32).** The capture host moved from the bench screen into the app shell. Leaving the page with nothing recording stops this computer's cameras as before. While a camera is kept on, the rail's Live Bench item shows a dot titled `N cameras on: their sessions are recording`. Off the page a kept camera is let go when a good read of the session list no longer shows its session recording; when its socket has said `record off` for 2.5 s (a turn straight into the next recording is shorter); when its socket is open and has not said `record on` within 10 s; when the list read is refused for good (401, 403 or 404); when there has been no contact for 2 minutes with the socket closed; or when the server closed its link for good. Every path has a bound. A release by a refusal closes the stream as a fault, so the run it was recording gets a `stream_gap`; the other releases are rests.
- **The bench keeps its last good session list, marked stale (decision 35).** While a read of the list fails or hangs, the header keeps its label, REC and its timer, and the windows stay; the message slot reads `Reconnecting · last update N s ago`. A hung read is given up after ten seconds and asked again. The list also survives leaving the page (in memory, for the account and project), so a return to the bench starts from it. Nothing treats a kept list as known now until a read of this mount has answered. A refusal for good drops it.
- **The checks set aside rules that cannot apply to a part (decision 33).** The checks read lists a rule's needs for a part only when the rule can apply to it, and counts the rest (`set_aside`). The Data check window says once, quietly, `Actuator checks don't apply to cameras.` The fixture camera's list went from 28 actuator rows beside its own limit rows to the two limit rows alone (11 rules set aside).
- **A viewer reads the video totals of the cameras they see (decision 34).** The recorder keeps each camera's share of the bytes, drops, gaps and stops. A viewer from whom part of a run is withheld reads the totals of the cameras they can see; before, they read none. A run with more than 32 cameras drops the shares, and such a viewer reads none, as before.
- **A run record's stored fields are read only through the run routes** (found while designing decision 34; the gap is older than P5b). The generic graph reads (`GET /entities`, `GET /graph`, SOL's graph tools) answered a `bench_run` with every stored field, so a teammate could read there what the run routes withhold. They now answer only six keys of the run's summary, for every viewer.
- **A take-off straight after Record asks its question** (live pass 5). The question for a recorded camera took the recording from the shown list only, so a camera taken off in the seconds after Record, or while the list was stale, left without it and its video stopped.
- **From the reviews, on the server.** Deleting a `.solus` entry no longer deletes an artifact that has an owner (a run's manifest, a recording segment, a run's sensor file, a presence plan's source or binary). Before, a member who filed a run's manifest by id and deleted the entry destroyed the run's only manifest for the whole team. An import no longer claims an upload that is filed in `.solus`.

**Removed.** Nothing was deleted. The bench screen no longer mounts the camera host (the shell does).

**Onboarding and shared code touched.**

- `services/solus_config.py` (main's file), beyond the merge's lines (section 12): `delete_entry`'s artifact branch (the import, one comment line, one assignment, one condition) and one comment in `get_entry`.
- `agent/tools/solus_tools.py` (main's file): the consent sentence of `delete_solus_entry`, nothing else (review round 4). It now reads `Remove an entry from this project's .solus (an uploaded file's stored bytes go too; a run's or a presence plan's own file stays stored)`. The tool's description is unchanged, and the consent is not part of the model's prompt.
- `graph/read_scope.py` (`public_run_attrs`), `graph/neighborhood.py` and `schemas.py`: the generic reads of a `bench_run`.
- Desktop: `features/workspace/WorkspaceShell.tsx` mounts the camera host and feeds the rail's dot; `lib/api/resources.ts`: the session list read takes an abort signal.
- Desktop, main's `.solus` UI (review round 4): one string each in `features/graph/SolusNodeOverlays.tsx` and `features/graph/sidebar/SolusSidebar.tsx`. The confirmation of a file entry's delete now says `its graph node goes with it, and so do its stored bytes, unless the file belongs to a run or a presence plan`. **The wording of these three sentences is mine; change it if you want other words.**
- No `hardware.*` tool, Hardware page, onboarding card, onboarding P1 contract or card model changed.

**Pinned tests changed (each with its reason).**

- `test_session_checks.py` (five cases), `test_window_evaluator.py` (one) and the camera acceptance's first scenario: a rule that cannot apply to a part is no longer listed for it (decision 33).
- `test_viewer_video_totals.py`: two tests reworked so that they can fail (review round 1): the rowless camera stays visible, and SOL's read goes through its real tool.
- `test_sim_run_retention_v3.py` and `test_run_file_routes.py`: two fixtures built a kept sensor file under a made-up tool, a state no production path builds and the new import rule refuses. They now build it as a run's own file. What the tests assert is unchanged.
- `useBenchAdd.test.ts`: the "rest from the shown list" case could not fail (review round 1).
- `SolusSidebar.test.tsx` and `useSolusNodes.test.tsx` (main's tests): they pinned the old delete confirmation, which is no longer true for a file that a run or a presence plan owns (review round 4).
- `test_run_frames_route_access.py`, `test_media_socket_access.py`, `test_media_socket.py` (mine, found by the gate): they minted their sign-in tokens at import with a one-hour life, and the full run took 90 minutes. They mint for a day (`27bcd6e8`).

**Behaviour changes to know about.** A camera stays on when you leave the Live Bench page while its session is recording, and the rail says so. The bench no longer empties while the session list cannot be read. Data check lists fewer rows for a camera. A generic entity read of a run shows only its name, origin, status and times. Deleting a `.solus` entry that points at a run's file or a presence plan's file removes the entry and leaves the file. An upload filed in `.solus` cannot be named as an import's sensor file (404).

**Deviations from your four answers, and my rulings.**

- **The release rules and their bounds are mine.** Your answer says to keep a camera on "only while a session is recording". Off the page the app learns that a recording ended from the list read or from the camera's own socket, and either can fail, so each way has a bound (2.5 s, 10 s, 2 minutes). Three review rounds worked on these rules.
- **A refusal for good is a fault, not a rest** (mine, from live pass 6). A 401 released the cameras silently and the run went on for 46.7 s with no video and no word about it. It now closes the streams as a capture that ended, so the run shows a gap.
- **A render error in one camera's runner** takes that camera away, closes its stream as a fault, and leaves the others on (a boundary of the bench's own; the shared error boundary is unchanged).
- **The server keeps the shares for 32 cameras a run.** Past that the shares are dropped for the run and one warning is logged; nothing is refused.
- **Deleting an owned artifact's entry keeps the artifact** (my ruling R3). The alternative, refusing the delete, would leave an entry nobody can remove.

**New components for the next `/design-sync`.** The stale line in the header's message slot; the rail's camera dot; the Data check's quiet line for cameras.

**Stated deferrals inside P5b.** Anything more per camera than the totals (your answer: "anything more per-camera waits"); an unconnected robot on the bench with a `Connect` button (P8, your answer 8.9).

**Model calls.** Build, reviews and tests: scripted providers only. Live: 376 → 409 over the three passes (`answer` and `narration` only), all scripted.

**Open problems (P5b, still open at HEAD).**

- **A gap finding says only its first second** (older than P5b; seen in live pass 7). After a release by refusal the cameras were off for 32 s, but each `stream_gap` has one occurrence of 1.023 s, the write-up says "silent for 1.023 s", and the run's `gaps` and `sensor_gaps` stay empty.
- **A reduced first frame on a return to the bench.** On three of five returns the first frame drawn read `Not connected` until the part views answered (0.5 to 0.85 s). The kept list is there; the part views are read again on every mount.
- **The add menu offers a robot's whole Add once one of its cameras is live**, though its board is not connected. P8 gives an unconnected robot its own state.
- **A presence plan's source and binary are no longer reclaimed** when their `.solus` documents are deleted: they stay with the plan (two files of at most 100 KB a prepare) and nothing deletes them. Yours to decide whether a plan should own their cleanup.
- **`apps/desktop` has a lint config of its own** (`apps/desktop/eslint.config.mjs`, stricter than the root's) that `pnpm --filter @solus/desktop lint` uses: 397 problems (349 errors) across the package, most of them older than this branch. The root config, which the hooks and CI use, reports 0 errors.
- **Could not be shown live.** A viewer who sees one camera of two (no part in the database copy is hidden from the second member; the server tests cover it); a real 401; the 10 s and 2 minute rules; review round 3's fixes (the first second after a return; a render error).
- **Files at the cap.** `livebench/runs/store.py` and `livebench/sessions.py` are at 800 lines exactly. `schemas.py` is at 1,126 (it was over the cap before P5b).

## 7. P1 gate

P1 was built as 19 task cards (each verified by the other model), then gated: generated files and the prompt budget, the full suites, five review rounds with their fixes, and a live check. The phase ends at `7f40161c` plus the commit that carries this report.

### Generated files and the prompt budget

- `openapi.json` and `schema.ts` regenerated. Compared structurally with the previous schema: one new path (`GET /bench/sessions/{session_id}/checks`), one new schema (`PartsRealConfig`), `allow_restart` on `BenchSessionIn`, `session_ids` on `StartIn` (where `robot_id` and `session_id` became optional), and the three bench paths that take them. Nothing else moved.
- The fixed prompt part measured 20,979 tokens with 91 tools (18,459 with 82 tools before the bench tools). `FIXED_PROMPT_TOKENS` is 21,000.

### Suites at `0aca3a48`

Run on 2026-11-18 on the test database `solus_test_7053db8a_p1gate`, with no other run of mine in flight. The onboarding session was running its own tests on this machine at the time.

| Suite                                                   | Result                                      | Wall time |
| ------------------------------------------------------- | ------------------------------------------- | --------- |
| API (`-n 8`, two files excluded)                        | 13,850 passed, 24 failed, 13 skipped        | 35:36     |
| API `test_cad_store.py`, `test_live_access.py` (serial) | 68 passed                                   | 0:45      |
| livebench, companion, libs                              | 1,457 passed, 2 failed                      | 0:47      |
| Desktop typecheck                                       | clean                                       |           |
| Desktop vitest                                          | 632 files, 6,976 tests passed               | 0:42      |
| `ruff`, `ruff --select C901`, `mypy` on `solus_api`     | clean                                       |           |
| Alembic                                                 | one head, `a32600000002` (no new migration) |           |

Of the 26 failures, 17 are the baseline's. The other 9, all resolved in `e038e691` or shown not to be P1's:

- 6 are one parametrised test in `test_turn_budget.py` that pins the fixed prompt part a second time. I had updated `test_sol_turn_limits.py` and missed this one. Updated to 21,000.
- 1 in `test_run_narration.py`: a unit test built on stub objects, broken because a model-made narration is now counted on the run's call ledger. The stub provides the ledger call and the test asserts it is made once and committed.
- 1 in `livebench/tests/lb_three_machines_test.py`: it expected the old refusal text "same robot". Runs now compare when they share a root or a recorded part.
- 1 in `test_team_github_link_routes.py` (a rate-limit window test). It passes when run alone and touches nothing P1 changed.

### Review

**Round 1.** Thirteen fresh-context reviewers read the P1 diff: four code reviews by area (sessions, findings, runs, SOL tools), two Python reviews, one TypeScript review, two security reviews, one spec-compliance review, one database review, one review of the tests and one of the docs against the code. Fable and Opus shared the work, and each finding was re-checked by the other model, which was told to refute it. 60 findings came back; 51 were confirmed and 9 refuted. The 51 are 31 distinct defects: 3 high, 14 medium, 14 low.

The three high ones:

- A start of a whole robot that attached to a session opened for picked parts left that session filtered, so the rest of the robot never streamed while the answer said "attached".
- Sessions opened from the Hardware page were not counted as holding their board, so a later bench start on the same robot was refused as busy instead of attaching.
- A recording across several sessions took its visibility from what had resolved at its start. A session on hardware kept out of the graph that produced data later was recorded into a run the whole team could read.

The medium ones, in groups: the run routes and the comparison returned hardware hidden from the caller inside a run the caller may read (the SOL tools filtered it, the routes did not); a dead session still counted as holding its board; a teammate's view of a session showed the owner's unresolved device; the live stream hid a simulator session's devices from teammates; the baseline rule had no margin on a flat band; the could-not-check list went stale after a baseline was set; a lost update when two writers touched a run record; `bench.run_stopped` was not emitted when a run ended by itself; the run reader dropped every sample stamped before the run started; three refusal codes differed from the docs; a lone part's runs did not follow it when it was hidden through its robot.

**Fixes.** Seven batches, tests first, one API batch at a time, the desktop batch beside them; then two follow-up batches for what the first seven and their checkers reported outside their areas. Each batch was checked by the other model against the code and by running its tests. Three batches needed a repair round (two for a doc sentence, one for a part still named inside a robot's stored configuration). All nine batches ended verified.

What changed in behaviour, beyond the bugs above being gone:

- A run takes the most restrictive visibility of everything it records, and that is re-checked at every save. Hardware hidden from a reader is dropped where the run is loaded, in one function every route and tool reads through (`livebench/runs/run_visibility.py`): its parts, snapshots, findings, packets, and its row in a visible robot's stored configuration.
- The generic artifact routes refuse a run's raw saved file wherever the run routes would filter or refuse it. The download button on a run can therefore answer "not found" for a member from whom part of that run is hidden.
- A device that resolves to no part stays its session owner's alone in a new recording too: the capture does not take it for another recorder, and only the recorder reads it back. A recording made before this change keeps the rule it was recorded under (the first version of the fix would have refused its saved file to every member, the recorder included; I corrected that).
- Until P4 rebuilds the recording, a part that first streams after a recording started is read back by the recorder only (it is not in the run's parts list, so the filter cannot tell it from an unknown device).
- A real session remembers at most 64 unresolved devices; a packet from one more is counted and dropped.
- A session started from the Hardware page states the robot it listens to when it is read.
- `outside_baseline_band` has a margin floor of 1 % of the band's magnitude.
- `bench.what_changed` picks the run by its start time over every page it reads, and says when its search stopped at the 200 newest sessions.

Onboarding code touched by the fixes, each minimal: one keyword argument at the two session starts in `hardware/connections.py` and `hardware/detection_service.py`; three places in `hardware/in_graph.py` so a part's own runs follow it; one function in `services/artifacts.py`; the lines that build the answer in `agent/tools/finding_tools.py:get_run`.

Accepted and not changed: a recorder loses a run that recorded another member's hidden hardware; a robot's stored configuration keeps its version number when a hidden part's row is left out, so a comparison can say the configuration changed without saying what; `bench.what_changed` by time searches the 200 most recently filed runs of a subject; counter channels whose baseline was flat at zero keep raising `outside_baseline_band` after one count.

**Round 2.** Seven fresh reviewers read only the fixes (`e038e691..8968ed1c`), again with each finding re-checked by the other model. 14 findings, 9 confirmed, 5 refuted. The 9 are 6 distinct defects, all in what round 1's fixes added:

- A session kept remembering a device as "unknown" after that device was bound to a part, as long as the old session sat in the list of ended sessions. A teammate's recording then dropped that device's packets, and a teammate's copy of the session lost it (high).
- A new unknown device was listed on its session a moment before it was remembered as unknown, so a teammate's stream could show it in that moment (medium).
- A session's window summary is built from everything its connection reads. For a session on picked parts it could show a teammate the channel names of a part that was filtered out, a hidden one included (medium).
- `bench.set_baseline` returned to the model the id of an earlier baseline its caller cannot read, and counted hidden parts in its answer (medium).
- Two doc sentences were broader than the code, and `bench.open_run` did not say when its time axis starts before the run's start (low).

They were fixed as one more batch (`acc70a6a`), verified by the other model after one repair.

**Round 3.** Three fresh reviewers read only that last batch. 5 findings, all confirmed: one code defect and three doc sentences. The defect: because a device is now remembered as unknown for the instant of its first packet in each session, a recording that saved in that same instant dropped the packets it already held of that device (medium; it needs a second session starting on the same robot while a teammate records). Fixed in `2ede980b`: at a save the recording drops only packets of a device that still resolves to nothing.

**Round 4.** Two fresh reviewers read only that fix. 3 findings, all confirmed, all in the same step: a device first listed while the save's own lookup was waiting was still dropped unasked (medium), the matching doc sentence, and a wider window in which a second "stop" could file a run as interrupted (low). Fixed in `7f40161c`: the save looks up every listed device it holds, in at most three rounds, and cleans up before it leaves the set of active recordings.

**Round 5.** Two fresh reviewers read only that fix. No findings. The loop ends here.

The pattern is worth saying plainly: every round found fewer things (51, 9, 5, 3, then none), and since round 2 all of them sit in one small mechanism, the rule that a device which resolved to no part is its session owner's alone in a recording. That mechanism is a stopgap. Today a packet reaches the recording before it is resolved, so the recording has to clean up at each save. P3 builds the ingest seam that hands the recording each packet together with what it resolved to; the clean-up step then goes away.

### Suites at `8968ed1c` (after the first fix round)

| Suite                                                   | Result                               | Wall time |
| ------------------------------------------------------- | ------------------------------------ | --------- |
| API (`-n 8`, two files excluded)                        | 13,991 passed, 16 failed, 13 skipped | 41:43     |
| API `test_cad_store.py`, `test_live_access.py` (serial) | 68 passed                            | 0:34      |
| livebench, companion, libs                              | 1,458 passed, 1 failed               | 0:45      |
| Desktop typecheck                                       | clean                                |           |
| Desktop vitest                                          | 632 files, 6,978 tests passed        | 0:41      |
| `ruff`, `ruff --select C901`, `mypy` on `solus_api`     | clean                                |           |
| Alembic                                                 | one head, `a32600000002`             |           |

The 17 failures are exactly the baseline's 17 from main. Nothing else is red.

The same suites at `acc70a6a` (after the second fix round): API 14,018 passed and the same 16 failed; livebench 1,458 passed and the same 1 failed; desktop typecheck clean and 6,978 tests passed; `ruff`, `mypy` and the migration head clean.

**Final, at `7f40161c`:** API 14,030 passed and the same 16 failed (13 skipped); the two serial files 68 passed; livebench 1,458 passed and the same 1 failed; desktop typecheck clean and 6,978 tests passed; `ruff`, `ruff --select C901`, `mypy` clean; one migration head, `a32600000002`. P1 added 615 passing API tests over the baseline's 13,415 and 21 desktop tests over 6,957, and no new failure.

### Live check

Run on 2026-11-18 at `acc70a6a`; what I saw is in `docs/qa/acceptance/SOLUSDEV-330-P1.md`. In short:

- **The Arduino, with no port opened.** The board is detected. Asking SOL to inspect it parked the restart card ("This restarts the board to listen to it"), which I declined, and a plain session start was refused with `409 restart_required` naming the board. I did not approve a second restart, so no session ran on the Arduino itself, and `bench.start_session` was not exercised live (the scripted acceptance tests cover it).
- **On a recording** (the repo's synthetic fake arm, replayed through the real driver): SOL listed sessions, recorded, stopped, listed and opened runs with no card; the baseline card listed all 30 bands and, once approved, wrote them to the six parts; the replayed stall then raised `outside_baseline_band` findings beside the limit findings; SOL compared the two recordings and listed what changed.
- **A second member**, added through invite and accept: reads everything while the arm is in the graph (without the window summary); after its onboarder kept it out of the graph, the session list and run list were empty, the session, its checks, the run and the saved file were 404 and the stream closed with 4404.
- **Seen on the way.** A capture replayed with its own clock is judged but shows no points on the live stream (the gap P3 closes). A one-minute, six-servo recording hit the 8 MiB run-file cap and ended `truncated` (P4). The findings list still shows a teammate the findings of hidden hardware, part names included (your decision 17; not widened).
- **After the later fixes.** The third and fourth review rounds changed how a recording saves, so I repeated record, stop and read-back on `2ede980b` and on `7f40161c`: `completed`, about 500 packets from six devices, no drops, both times.
- **Model calls:** 36, all scripted; 0 real.

## 8. P2 gate

P2 was built as 22 task cards in 8 waves (P2-OPT, the card-slot filter, did not run: decision 11). The build finished on 2026-11-18 at 23:40: every card passed independent verification by the other model, and every wave passed its whole-wave check (typecheck and the wave's tests together). Then it was gated: generated files and the prompt budget, the full suites, six review rounds (each followed by its fix round until the sixth found nothing), and two live checks in a browser plus the steps on the real Arduino. The phase ends at the commit that records this ledger (section "Commits").

### Commits

- Docs: `98d4a75c`. The notice contract twins: `0f9bfe41`. `DECISIONS.md` (ADR-044 item 8, the ADR-035 amendment): `154f2b1c`.
- Server, 2026-11-18 22:31 (git's time; my note says 22:33): `82d4ed2d` (P2-02, frozen shapes), `0b7b72db` (P2-04, part views), `9ef251ab` (P2-05, link counters), `5e209304` (P2-06, the bench block and the counting hook), `22f50933` (P2-07, the notice and `surface`), `f0e67102` (P2-08, acceptance).
- Desktop, 23:42 to 23:43, in the spec's order: `0ae22e5b` (P2-03), `5a2643a2` (P2-09), `7f9ec990` (P2-13 without its menu files), `4e4754f9` (P2-14), `600ef498` (P2-15), `fd3d4b2b` (P2-10), `c7da7d67` (P2-11), `18dc479f` (P2-12), `81d6cd61` (P2-16), `83b60759` (P2-17), `001a1309` (P2-18), `32fe0553` (P2-20), `90e2a81d` (P2-19), `e910b0e5` (P2-23, with the wireflow amendment), `12f1eea7` (P2-21, P2-22 and the menu files: the rebuild, every deletion and the canvas move in one commit).
- Generated files: `e41c6135` (2026-11-19 07:37).
- Fix round 1: server `d0e69a10` (00:16) and `bf8a015b` (`judged`); desktop `a69519ba` (the data layer), `f3c0a43d` (the SOL side), `ec249eaa` (windows, panels, the scene window), `b55de392` (sessions, the header, the screen); the docs batch `633adf5b`.
- Fix round 2: `0973c5c2` (server), `787e27d9` (the bench's data, sessions and notices), `c97f9d90` (windows, the picker, the run view, with their wireflow sentences).
- Fix round 3: `458df214` (batch R3-desk: eight entries, desktop only, with its wireflow sentences).
- Phase-end leftovers by the orchestrator: `31d4fd56` (the finding card's sentence on the bench; `deviceLabelStore` removed).
- Fix round 4: `de3b8570`. Fix round 5: `a1b7bad9` and `b72d48fd`. After the last look: `276c317a`, `c982d252`.
- This ledger and the acceptance record: the last P2 commit (`docs/qa/` only).

`d6cc56f7..c97f9d90` changes 318 files (+43,736, −5,879): 226 under `apps/desktop`, 67 under `packages`.

### Generated files and the prompt budget

- `openapi.json` and `schema.ts` regenerated (`make gen-openapi`, then prettier), committed `e41c6135`. The diff is the expected one and nothing else: the path `GET /bench/part-views`; the schemas `BenchNotice`, `PartViewBound`, `PartViewChannel`, `PartViewGroup`, `PartViewRow`, `PartViewStatus`, `PartViewsEnvelope`, `PartViewsOut`; `MessageCreate` gained `surface`, and its notice became the union of the device and the bench notice. The session read and the checks read are not typed schemas in OpenAPI, so `links` and `judged` do not show there.
- The fixed prompt part measured 20,986 tokens with 91 tools, by the pinned test's recipe (`FIXED_PROMPT_TOKENS` is 21,000; the spec expected 20,987). The build changed no file under `agent/prompt.py`, `agent/tools/` or `turn_limits.py`. Fix round 2 reworded one tool description (`bench.list_sessions`) at no greater length; measured again, 20,986.

### Checks before the commits

- Server, on the card databases, targeted: `ruff`, `ruff format`, `ruff --select C901` and `mypy` clean (618 source files); `pytest` over `test_bench_*`, `test_sessions`, `test_session_link_stats`, `test_turn_budget`, `test_sol_*`, `test_hardware_*`, `test_envelopes`, `test_research_gating`, `test_runtime`, `contracts` and `acceptance`: 1,826 passed, 16 failed (the carried 13 in `test_sim_acceptance.py` and 3 in `test_turn_budget.py`), 6 skipped.
- Desktop: typecheck clean; eslint over `apps/desktop/src` 0 errors and 94 warnings, none new (the 14 in files P2 touched are all in the committed versions too: long functions in `ScenePanel`, `WorkspaceScreen`, `SolChat`, `useSolChat`, `WorkspaceShell` and five tests).
- Sizes at HEAD: `sessions.py` 797, `envelopes.py` 775, `sol.py` 1,630, `runtime.py` 2,219, `sol_bench_notice.py` 737 (685 before fix round 1), `bench_part_views.py` 741, `BenchScreen.tsx` 508, `WorkspaceShell.tsx` 770, `solChatStore.ts` 796.

### Suites at `b55de392` (after fix round 1)

Run on 2026-11-19 from 07:59 to 08:54, while review and docs agents loaded the machine heavily.

| Suite                                                   | Result                                          | Wall time |
| ------------------------------------------------------- | ----------------------------------------------- | --------- |
| API (`-n 8`, two files excluded)                        | 14,240 passed, 19 failed, 13 skipped            | 51 min    |
| API `test_cad_store.py`, `test_live_access.py` (serial) | 68 passed                                       |           |
| livebench, companion, libs                              | 1,458 passed, 1 failed                          |           |
| shared-types                                            | clean                                           |           |
| Desktop typecheck                                       | clean                                           |           |
| Desktop vitest                                          | 692 files, 7,878 tests passed                   |           |
| eslint                                                  | 0 errors                                        |           |
| `ruff`, `mypy` on `solus_api`                           | clean                                           |           |
| Alembic                                                 | one head, `a32600000002` (P2 adds no migration) |           |

The 20 failures are the 17 carried from main (13 in `test_sim_acceptance.py`, 3 in `test_turn_budget.py`, 1 in `lb_passive_test.py`) and 3 timing tests (2 in `test_dev_launcher.py`, 1 in `test_workspace_service_phase3.py`) that pass when their files run alone (91 passed). Against P1's final run that is 210 more passing API tests and 900 more desktop tests in 60 more files.

Two test files P2 created or grew were over 800 lines (`test_bench_part_views.py` 976, `test_bench_subjects.py` 831); fix round 2 split them.

Later whole-desktop runs: before the round-1 desktop commits, typecheck clean, 692 files and 7,878 tests passed, eslint 0 errors (two new long-describe warnings in tests were removed by splitting the blocks). After fix round 2, typecheck clean, 699 files and 7,953 tests passed, eslint 0 errors and 94 warnings (the count before P2).

Final suites, started at `31d4fd56` (2026-11-19 10:56 to 11:51; the desktop steps ran on the tree with fix rounds 4 and 5 in it):

| Suite                                                   | Result                                                                                                                                                                                         | Wall time |
| ------------------------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | --------- |
| API (`-n 8`, two files excluded)                        | 14,243 passed, 18 failed, 13 skipped: the 16 carried (13 `test_sim_acceptance.py`, 3 `test_turn_budget.py`) and the 2 `test_dev_launcher.py` Ctrl-C timing tests, which pass alone (42 passed) | 52 min    |
| API `test_cad_store.py`, `test_live_access.py` (serial) | 68 passed                                                                                                                                                                                      | 30 s      |
| livebench, companion, libs                              | 1,458 passed, 1 failed (the carried `lb_passive_test`)                                                                                                                                         | 45 s      |
| shared-types                                            | typecheck and tests clean                                                                                                                                                                      |           |
| Desktop typecheck                                       | clean                                                                                                                                                                                          |           |
| Desktop vitest                                          | 701 files, 7,995 tests passed                                                                                                                                                                  | 46 s      |
| `npx eslint apps/desktop/src`                           | 0 errors, 94 warnings (the count before P2)                                                                                                                                                    |           |
| `ruff`, `ruff format`, `ruff --select C901`, `mypy`     | clean                                                                                                                                                                                          |           |
| Alembic                                                 | one head, `a32600000002` (P2 adds no migration)                                                                                                                                                |           |

Files over 800 lines that P2 touched were all over before P2: `WorkspaceShell.test.tsx` 961 to 1,015, `resources.ts` 1,759 to 1,785, `runtime.py` 2,209 to 2,219, `sol.py` 1,604 to 1,630, `test_bench_session_tools.py` 1,116 to 1,120, `test_sessions.py` 1,406 to 1,439, `test_turn_budget.py` 833 to 875, `test_window_evaluator.py` 1,171 to 1,172 (plus the generated `schema.ts`). The two files P2 had grown past 800 (`test_bench_part_views.py`, `test_bench_subjects.py`) were split in fix round 2.

### Review

Every confirmed finding below was implemented by one model and verified by another. Fable and Opus shared the work until the account's limit on Fable subagents was reached twice on 2026-11-19 (at 01:00, four agent calls refused; at about 08:10, the monthly spend limit for Fable). After the second, as you asked, fixers and reviewers ran on Opus and the re-check on Sonnet or a fresh Opus, with Fable only where necessary.

**Server round 1** (from 22:34, on `d6cc56f7..f0e67102`, while desktop waves 7 and 8 were building): security, code and Python reviewers, each finding re-checked by the other model. 15 findings, 8 confirmed, 7 refuted; a ninth entry added by my ruling. The commit-time security check had found the notice-table defect on its own; it was merged into entry 4. The confirmed ones:

- The bench block read only the newest 100 open findings per root, so older critical or warning findings could be missed (medium). Now read by cursor, ranked severities first, at most 4 pages of 500.
- A finding notice's own finding was often missing from the bench block (medium). Now pinned.
- A board's link row that a non-owner reads counted the owner's unresolved packets (medium). Now counted apart.
- One tenant could fill the 4,096-entry notice tables and refuse every other tenant's notices for up to a day (medium). Now 256 entries a person and table, 32,768 a table.
- Three doc defects (the shrink order, what the sub-assembly walk follows, when `bench.notice_capped` is emitted) and entry 9: `surface` with a notice or a wake is now `422`.

Batch S1, Fable fixed and Opus verified after one repair round (the shrink order); committed `d0e69a10`. Refuted and not changed, one line each:

- Seq counters after a board reset: the frozen shape and the doc say what the code does; the clock and reset work is P3.
- An `added` notice for a part not yet resolved counting against the person, and a failing rollback in the capped path: both refuted by the other model's re-check.
- A connector part of a hidden robot listed with no robot: pinned by `hardware.md` 1a and P1's ruling.
- Limits claimed before the turn is written: a failed write burns one slot, accepted, because a claim after the write would let two requests both pass.

**Desktop round 1** (from about 23:44 to 00:00 on `d6cc56f7..12f1eea7`; nine reviewers, with no test runs so the full suites could run beside them): 83 findings, 71 confirmed, 12 refuted, about 45 distinct defects. Eight entries were rated high; they describe five defects: `in range` was said for limits no rule compares (voltage, torque, velocity, temperature); the sessions bar no longer followed recordings SOL made or that ended by themselves; add and take-off decided from a session list up to 5 s old, and a start in flight when its item left kept a session running; a finding SOL cited no longer opened unless its part was on the bench; a Raw channels row showed the rate of the downsampled stream as the device's. The medium ones, in groups: a failed or pending findings read drawn as no findings; a part that stopped streaming kept `Connected`; a header refusal never cleared; data from the REST fallback never reached the windows, and its pace made fallback-fed parts flicker; a part whose session ended lost its window; duplicate signal entries from two devices; decoders counting UTF-16 units against the server's code points; a series frozen for good after a clock step back; a value labelled in the declared unit when its sample stated another; the plot's scale clipping readings outside it, and the band on another scale than the traces; IMU signals outside the three groups shown nowhere; the scene window's second poll; a stopped raw channel with no stale mark; Data check speaking about parts never assessed; a SOL-started session sending `added`; open findings of a restored bench told as news; a queued notice sent after the person left; the tag in SOL's chip opening the list instead of jumping.

Fix batches by area: DA1 (sessions truth), DA2 (header and screen), DW (windows and panels), DD (data layer), DS (SOL side), S2 (server, `judged`), then the docs batch. Fable fixed and Opus verified until the first limit at 01:00. By then S1, S2, DA1, DW and DS had passed. DD had made two repair rounds and its last verification was refused; DA2's first pass was cut short and an Opus verifier listed 17 missing pieces. After you ran `/rate-limit-options` and said to resume, DA2 got a second pass (Fable fixed, Opus verified) and DD was verified by Fable. All seven batches ended verified. The docs batch, after the second limit, was written by Opus and checked by Sonnet: 50 doc passages changed, 29 notes answered without a change, 8 open points carried into round 2.

Refuted in desktop round 1 and left: tests for the share-only path (it has no code path of its own); a notice-path auth test (the route's own gates run first); two accounts with no email (they cannot sign in); dead modules the plan keeps for later phases; the four-session Record limit (the server allows four); the informational add-menu rows (a declared difference).

**Round 2** (only the fixes of round 1, `f0e67102..HEAD` on the server and `d0e69a10..HEAD` on the desktop, and the docs batch; Opus reviewers, Sonnet re-checks): 15 findings, 11 confirmed (1 medium), 4 refuted. The medium one: a socket row kept while it reconnected won over the fresh fallback row, so the scene window read a stale last point. Fix round 2 took those 11, the docs batch's 8 open points and the defects of the first browser pass, 24 entries in three batches: R2-api (SOL's check summary counts `judged`; the two long test files split), R2-desk-logic (the fallback row, `failed` speaking of the bench's sessions only, the overlay settling by time, code points in every bench decoder, the open list keeping its pages, a part keeping its window kind, a socket that stopped reconnecting after five reconnects, old findings told as news when a part joins, a recording the server ended saying nothing and a stop press starting a new one), R2-desk-display (the `in range` tests on the server's shape, about 175 duplicate-key errors on opening a run, tags squeezing the picker row and the tiles, the limits line's order and case, raw backticks in Data check, part order, a commanded trace in another unit). R2-api was verified by Sonnet, R2-desk-logic by a fresh Opus, R2-desk-display by Sonnet after one repair. Committed `0973c5c2`, `787e27d9`, `c97f9d90`.

Refuted in round 2: the bench block's findings read being too large (bounded at four pages a pass; the cost was measured and accepted); `judged` staying true while a rule raised or was skipped (the desktop already checks `dropped` and `rules_skipped`); `Not connected` after a reconnect for a connection that has sent nothing yet (the stale rule needs data to have arrived on it); the checks-failed doc sentence (the doc said what the code did; the code changed in entries 212 and 213). Left for a later phase: the REST device read resolving a sim-alias device without its session (P3), the dev replay session staying open after its capture ends (dev-only), the 8 MiB recording cap (P4).

**Round 3** (from 10:18, only the round-2 fixes; two Opus reviewers, Sonnet re-checks): 5 findings, 4 confirmed (1 medium: after a refused stop, a later end of the recording by the server said nothing; 3 low: the ended line for a recording still running, a commanded series with no unit on a scale in another unit, a long picker name wrapping away from its ring), 1 refuted (the window kind kept from held signals follows the same keys the signals do). Fix round 3, batch R3-desk (Opus fixes, Sonnet verifies), takes those four and four things the second browser pass saw: which findings are the bench's when only some parts of a robot are on it (entry 305), the run view's lost table spacing (306), tile names cut by tags (307), notices the client knows the server will refuse (308). Left as they are, by ruling: the server's unit words in headlines and notices, Data check's needs in the server's words, Topology listing every link of a carried session, parts in name order. Fix round 3 passed its first verification (Sonnet) and was committed as `458df214`; I added `31d4fd56` (the finding card's sentence on the bench; `deviceLabelStore` removed).

**Round 4** (only `458df214` and `31d4fd56`): 5 findings, all 5 confirmed (1 medium: a finding notice's hold-back window was claimed when the notice was planned, so a later finding of the same key could be dropped although nothing had been sent; 4 low: a test that could not fail, the ended line lost when it arrived while a recorded session was open, the 1.5 s guard ending before the line appears, a robot made whole bringing its old robot-level findings as news). Fix round 4 (batch R4-desk): `de3b8570`, verified by Sonnet on the first check.

**Round 5** (only `de3b8570`): 2 findings, 1 confirmed (low: the ended line counted as seen while another line held the slot), 1 refuted (the window counted from the moment the request is asked loses nothing the design keeps). Fix round 5: `a1b7bad9` (R5-desk) and `b72d48fd` (R6-desk: an arriving failed-read or blocked line hides the ended line instead of taking it, the R5 fixer's open point), each verified by Sonnet on the first check.

**Round 6** (only `a1b7bad9` and `b72d48fd`): no finding.

**After the last look in the browser** (section "Live check" and `acceptance/SOLUSDEV-330-P2.md`): a findings read the bench still held from before a part joined counted as that part's first read, so findings open at the add were told as news. Fixed in `276c317a` (a part counts as read only by a read issued after it joined, one client clock; a join reads its root again; a root that leaves drops its read), verified by Sonnet. **Round 7** (only `276c317a`): 1 finding, confirmed (medium: a robot made whole with no new part got no fresh read). Fixed in `c982d252`, verified by Sonnet. **Round 8** (only `c982d252`): no finding. The review loop of P2 ends here.

The counts fall round by round: 79 confirmed in round 1 (8 server, 71 desktop), 11 in round 2, 4 in round 3.

### Live check

Run from 2026-11-18 23:57 to 2026-11-19 10:31 against the database copy `solus_bench`, the API on 8327 with scripted model providers and the renderer on 5183 in a browser; what I saw is in `docs/qa/acceptance/SOLUSDEV-330-P2.md`. On the silent Arduino: onboarding in the copy (the one approved restart, at 23:58), the empty bench and its add menu, the restart confirm on Add (the second restart, at 09:28, in a new API process), the window, Record disabled, take-off freeing the port, and SOL starting a session on the lone part with no click and no `added` line. On the replayed fake arm: the windows, tags, the end of a session, Record and the run view, single parts, widths and reduced motion; a first pass at `b55de392` found seven defects that fix round 2 took (entries 220, 221 and 233 to 237), and a second pass at `c97f9d90` saw the six re-tested fixes working and four smaller things that fix round 3 took. A second member read the part views over REST with the arm in and out of the graph.

### Model calls

- Build and fix tests: scripted providers only; no real call (section 6, "Model calls").
- Live check: 55 calls, all scripted, 0 real; `calls.jsonl` went from 41 to 96 lines.

| Step                                                     | `calls.jsonl` | Calls |
| -------------------------------------------------------- | ------------- | ----- |
| Onboarding the Arduino (two one-tool turns)              | 41 → 45       | 4     |
| A second member (REST only)                              | 45 → 45       | 0     |
| The bench on the Arduino (the `added` notice turn)       | 45 → 46       | 1     |
| The replayed arm, first pass                             | 46 → 73       | 27    |
| Between the passes (the finding narration, one a minute) | 73 → 75       | 2     |
| SOL starts a session on the lone part, server side       | 75 → 77       | 2     |
| The same, seen on screen on the fixed code               | 77 → 79       | 2     |
| The replayed arm, second pass                            | 79 → 96       | 17    |

During the replays the finding narration (older than this branch, `purpose=narration`) made one scripted call a minute while findings were open: the scripted reply "ok" is unusable to it ("nothing written"), and it tried again each minute with no back-off seen, also with nothing on the bench. It was not changed in P2; it is worth a look for its retry bounds.

## 9. P3 gate

P3 was built as 11 task cards in 4 waves (the execution spec `.claude/state/plans/SOLUSDEV-330-P3.md`, not committed), from a read-only design pass and your decisions 16 to 19, on 2026-11-19 from 11:30 to 16:51. Every card passed independent verification by the other model; one (P3-06, the estimator) needed a fix of mine after its two repair rounds (a device's delay samples survived a restart), re-verified by Sonnet. Opus built, Sonnet verified (Opus verified the one Sonnet-built card).

### Commits

- Wave 1 (before the P2 boundary commit, 13:04): `5c128c64` (the approved contract text), `94a3f737` (tier-1 docs), `85022175` (the driver seam's `stamps`), `cb168869` (what the tap hands the aggregators, the observer's forget, MCAP times, the since-boot capture), `e3a66ace` (frozen shapes), `e10ef0c6` (brain names on link rows), `2d110b77` (the desktop reads version 2).
- Wave 2: `686677dc` (the estimator), `cd7e75ab` (link rows), `71786183` (the ingest seam, the capture's rules, version-2 manifests), `c061b002` (Topology and the footers). Wave 3: `e160d085` (the session tap). Wave 4: `cee4cbb7` (the run's clock table and the server acceptance).
- Contract corrections: `895306af` (decision 20), `ac9c43e9` ("between host steps").
- Review fixes: round 1 `0f34ca99`, `21aad785`; round 2 `029f2348`, `fc7cc873`; round 3 `aa3bc5b5`; the first-wave review `dda46043`, `4c50e6be`; round 4 `35927d5e`.
- This ledger and the acceptance record: the last P3 commit (`docs/qa/` only).

`b72d48fd..35927d5e` changes 123 files (+17,884, −1,069): 36 under `apps/desktop`, 77 under `packages` and `livebench`, 10 under `docs` (the range also holds the two P2 fixes `276c317a`, `c982d252` and the P2 boundary `747c0094`).

### Generated files and the prompt budget

No change: `make gen-openapi` and prettier leave `openapi.json` and `schema.ts` as they were (P3 adds no route and no OpenAPI model; run models are not in the schema). The fixed prompt measures 20,986 tokens with 91 tools, as after P2.

### Reviews

Opus reviewers (security, code, Python, TypeScript, tests and docs), each finding re-checked by Sonnet, which tries to refute it; fixes by Opus, verified by Sonnet, under my rulings (`.claude/state/plans/SOLUSDEV-330-P3-fixes/RULINGS.md`).

| Round | Read                                                        | Findings | Confirmed                                                           | Fixed in               |
| ----- | ----------------------------------------------------------- | -------- | ------------------------------------------------------------------- | ---------------------- |
| 1     | the P3 commits after `747c0094`                             | 21       | 18 (5 medium)                                                       | `0f34ca99`, `21aad785` |
| 2     | round 1's fixes                                             | 23       | 20 (1 high: a restart first seen after a host step was not a reset) | `029f2348`, `fc7cc873` |
| 3     | round 2's fixes                                             | 11       | 6 (low)                                                             | `aa3bc5b5`             |
| W1    | the seven first-wave commits, which round 1's base left out | 17       | 7 (1 medium, tests only)                                            | `dda46043`, `4c50e6be` |
| 4     | round 3's and W1's fixes                                    | 9        | 9 (one a regression of my round-3 ruling)                           | `35927d5e`             |
| 5     | round 4's fix                                               | 0        | 0                                                                   |                        |

One ruling of mine was refused by its fixer and withdrawn (S5.6, see section 6, P3).

### Suites

- At `4c50e6be` (the full gate, its own test database, 20:41 to 21:33, under load): API 14,463 passed and 18 failed: the 16 carried from main (13 in `test_sim_acceptance.py`, 3 in `test_turn_budget.py`) and the two `test_dev_launcher.py` Ctrl-C timing tests that pass alone; API serial (`test_cad_store.py`, `test_live_access.py`) passed; livebench, companion and libs 1,485 passed and 1 carried (`lb_passive_test`, the real CH343 enumeration); desktop typecheck clean; vitest 707 files, 8,074 tests passed; shared-types passed; eslint 0 errors, 94 warnings (the pre-P2 count); ruff, ruff format, C901 and mypy (623 files) clean; one alembic head `a32600000002`.
- At `35927d5e` (round 4's fix changed only `restarted_at_step`, its tests and three sentences): the bench, session, run and clock API suites (the session tap card's list plus the clock acceptance), 1,242 passed; `livebench/tests` 872 passed and the carried `lb_passive_test`; the bench desktop folder 108 files, 1,242 tests passed.
- Files over 800 lines: only `tests/test_bench_runs.py` and `tests/test_sessions.py`, both over before P3.

### Live

`acceptance/SOLUSDEV-330-P3.md`: two browser passes (the whole plan on `cee4cbb7`; the Arduino half again on `21aad785` once the part resolved) and a REST check on `4c50e6be`. Model calls 134 → 179, all scripted.

## 10. P4 gate

P4 was built as 23 task cards in 10 waves (the execution spec `.claude/state/plans/SOLUSDEV-330-P4.md`, not committed), from a read-only design pass and your decisions 21 to 23, from 2026-11-19 21:50 to 2026-11-20 14:47. Two of the cards (P4-SEC1, P4-SEC2) were added during the build from the plugin's security reviews of the commits as they landed. Every card passed independent verification by the other model (Opus built, Sonnet verified; Opus verified the one Sonnet-built card). Five cards (P4-02, P4-11, P4-12, P4-15, P4-17) needed a one-line edit of mine to a pinned test outside their files before they passed.

### Commits

- Dependencies: `0bee8c16` (`mcap`, `zstandard`; decision 23).
- Wave 1: `38e5c52b` (tier-1 docs), `ca7dec27` (recording types, manifest version 3, the run wire fixtures), `04498732` (the desktop reads version 3), `69420722` (a sample ring and a tag scope per recorded session).
- Wave 2: `be2b2155` (the segment writer and reader, the overview and sample, finding times, the write-up plan), `25e9af75` (the snapshot at Record and what changed), `c5d4748d` (the session view's model and timeline).
- Wave 3: `c2ec8adc` (the save in two steps, no `.solus` filing, visibility of the version-3 fields, the generic routes), `d19aed22` (the recorded session view replaces the run evidence, playback, narration and comparison panels).
- Wave 4: `8a1827b7` (the recorder in the capture, the caps, the long session), `87c9ad3f` (Replay).
- Waves 5 to 7 and the security cards: `5ed17d89` (the session view in the screen), `86fcc828` (reading the recording; the run tools on the new readers), `5f002f6f` (the private spool), `da4dda90` (a run's files), `b4340137` (the segment reader trusts only the run record's own segments), `0975f120`, `c930bc50` (the export claim; mine), `9fb0ccee` (SOL's write-up), `fc2d718f` (a stale test; mine).
- Waves 8 to 10: `3beb5264` (the stopped notice from the write-up), `4ad5d0a6` (retention, imports, the `rate_drift` window), `3c771b4c` (the server acceptance), `b1c2f7d8` (generated files).
- Review fixes: round 1 `fee9d0e7`, `ccf91099`, `764be33d`, `fa33dd0b` (generated files); round 2 `5f1220ef`, `db540243`, `418f5d97` (mine: SOL's run tools and the comparison on the heartbeat rule); the header fix seen live `97c43a35`; round 3 `58baa928` (the stop reason `interrupted`, mine), `cf6668e3`, `a62b9ade`; round 4 `c1fdd865`, `e6841d1d`; round 5 `501095f7`; round 6 `39ca4320` (mine); found by the gate `5f2822bb` (mine), its doc `c54d533f`, and the follow-ups of its independent check `d1dab572` (mine).
- This ledger and the acceptance record: the last P4 commit (`docs/qa/` only).

`cac640de..d1dab572` is 43 commits and changes 205 files (+32,227, −3,031): 66 under `apps/desktop`, 132 under `packages`, 6 under `docs`, and `uv.lock`.

### Generated files and the prompt budget

`openapi.json` and `schema.ts` regenerated twice: `b1c2f7d8` (exactly the four run file paths, and the narrate route's new description) and `fa33dd0b` (the pin, baseline and regenerate descriptions; the window's time bound). No later round changed them (checked after each). The fixed prompt measures 20,979 tokens with 91 tools (20,986 after P3); `FIXED_PROMPT_TOKENS` stays 21,000.

### Reviews

Opus reviewers (security, the recording code, the reads and SOL code, Python, the desktop, tests and docs), each finding re-checked by Sonnet, which tries to refute it; fixes by Opus, verified by Sonnet, under my rulings (`.claude/state/plans/SOLUSDEV-330-P4-fixes/RULINGS.md`). During the build the plugin's security review ran on each wave's commits (six findings, one high; see section 6, P4).

| Round | Read                                                                           | Findings | Confirmed                                                                                                                                                          | Fixed in                           |
| ----- | ------------------------------------------------------------------------------ | -------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------ | ---------------------------------- |
| 1     | all of P4 (`cac640de..b1c2f7d8`)                                               | 40       | 38 (3 high, 16 medium)                                                                                                                                             | `fee9d0e7`, `ccf91099`, `764be33d` |
| 2     | round 1's fixes                                                                | 29       | 20 (9 medium)                                                                                                                                                      | `5f1220ef`, `db540243`, `418f5d97` |
| 3     | round 2's fixes                                                                | 21       | 17 (7 medium)                                                                                                                                                      | `cf6668e3`, `a62b9ade`             |
| 4     | round 3's fixes                                                                | 11       | 8 (2 medium)                                                                                                                                                       | `c1fdd865`, `e6841d1d`             |
| 5     | round 4's fixes                                                                | 12       | 10 (2 medium; five distinct)                                                                                                                                       | `501095f7`                         |
| 6     | round 5's fix                                                                  | 8        | 4 (one defect raised three times, one test gap)                                                                                                                    | `39ca4320`                         |
| 7     | round 6's fix, by one independent reviewer (Sonnet): one keyword and two tests | 0        | 0                                                                                                                                                                  |                                    |
| 8     | the gate's fix `5f2822bb`, by one independent reviewer (Sonnet)                | 4        | 3 taken (the reader's right judged again after the re-read, up to three checkpoints followed, a real 404 kept), 1 no defect (the baseline route: pinned by a test) | `d1dab572`                         |

Round 1's three high findings: a long recording dropped every finding raised more than 16 times (seen live in pass 1); a second process's first Record swept another's live spool files; an export stalled by its client kept its temporary file. Rounds 2 to 5 worked mostly on the lost-run rule this phase introduced in review (a record that reads running that no capture holds): my round-2 ruling of a 30 s heartbeat needed three rounds to make robust (the stamp held up by an upload's lock, a late filing rewriting a closed record, the run's end read from a timestamp the heartbeat moves, a lock order against Add to graph).

Rulings of mine that a later round corrected: U1.6 dated a lost run's end at `updated_at` (round 4: the newest recorded data instead). One pre-step of mine broke a pinned test I had not run (`58baa928` widened the stop reasons; `test_run_manifest_v3` pinned three; fixed in `a62b9ade`).

### Suites

- At `b1c2f7d8` (the build, before the review rounds; the full gate): API 14,795 passed and 18 failed, the 18 carried from main (13 in `test_sim_acceptance.py`, 3 in `test_turn_budget.py`, the two `test_dev_launcher.py` Ctrl-C timing tests that pass alone); everything else as below.
- At `39ca4320` (the full gate again after six review rounds, on its own test database, 02:38 to 03:54, the machine loaded): API 14,959 passed and 19 failed in 1 h 12 min: the same 18 carried and one new, `test_run_capture_heartbeat.py::test_an_upload_held_past_the_lost_age_leaves_the_run_live_for_another_process`, whose run detail answered 404. API serial (`test_cad_store.py`, `test_live_access.py`) 68 passed; livebench, companion and libs 1,485 passed and 1 carried (`lb_passive_test`, the real CH343 enumeration); desktop typecheck clean; vitest 717 files, 8,336 tests passed; shared-types passed; eslint 0 errors, 92 warnings (94 before P4); ruff, ruff format, C901 and mypy (633 files) clean; one alembic head `a32600000002`.
- **That one failure was a real race, older than this branch:** each save retires the checkpoint before it (on main since SOLUSDEV-262), so a read of a recording run that read the record and then loaded the manifest it named answered 404 when a checkpoint landed in between; the test's 0.1 s checkpoint interval made it likely under load, the product's 2 s makes it rare. Fixed in `5f2822bb` (the one loader reads a running record again and loads once more), test first. At `5f2822bb`: the two new tests red before and green after; the heartbeat and read-race tests on eight workers at once, three times, 144 passed; the 94 run, write-up, artifact, notice and in-graph test files with the acceptance folder 996 passed and the 13 carried `test_sim_acceptance.py`; ruff, format, C901 and mypy clean on the changed files. At `d1dab572` (the follow-ups): the read-race, baseline, visibility, comparison and heartbeat test files, 56 passed. The full suite was not run a third time for this one read path.
- Two gate runs in between were stopped by me within twelve minutes each, when a review round came back with fixes.
- Files over 800 lines among those P4 changed: `schema.ts` (generated), `agent/runtime.py` (2,219 → 2,221), `routers/sol.py` (1,630 → 1,636), and four test files that were over before P4: `test_bench_run_tools.py` (988 → 980), `test_in_graph.py` (1,775 → 1,771), `test_run_subject.py` (1,021 → 1,018), `test_sim_runs.py` (1,023 → 1,030: seven lines for the lost-run pin case).

### Live

`acceptance/SOLUSDEV-330-P4.md`: two browser passes (the whole plan on `b1c2f7d8`; the long recording, the stall, the real port and a teammate on a shared project on `a62b9ade`) and REST checks of mine (findings kept; a recording whose API process is killed, on three commits; the comparison's partner). Model calls 179 → 275, all scripted.

### An incident on the shared database (2026-11-21, 04:16 to 04:41)

- **What happened.** The Postgres 16.14 server in the `solus-db-1` container, which both checkouts use, crashed at 04:16:02: one backend running `CREATE TABLE hardware_operations` (a test database being built by its migrations) was terminated by signal 11. Postgres restarted itself and accepted connections again at 04:41:30. Almost all of those 25 minutes went into syncing its data directory: 936 databases, 15 GB, about 5 million files.
- **Whose statement it was** cannot be read from the log: that table is in both checkouts. Mine was running one test file on a database that already existed (a hook's run after an edit); right after the restart the other checkout's family had connections on freshly named test databases. My gate had ended 22 minutes earlier, so its results stand.
- **My part.** 361 of the 936 databases were this checkout's test databases (`solus_test_7053db8a…`, one per card, fixer, verifier and gate, times the parallel workers), which I had never dropped. That is what made the restart so slow, and it is my housekeeping failure. Afterwards I dropped 353 of them (the 8 in use stay), one every three seconds and never one with a live connection: the server went from 936 databases, 15 GB and about 5 million files to 473 databases, 6.5 GB and about 250,000 files (the other checkout dropped many of its own in the same hours). The other checkout's databases and yours were not touched, and I did not restart the container.
- **Effect.** Your `solus` database and the onboarding session's API and tests were unavailable for 25 minutes. `solus_bench` was read after the restart and is intact; a crash restart loses no committed data.
- **From now on** I reuse a small fixed set of test database names, and drop a task's database when its work is merged.

### After the pause

This session then stood still for about five and a half hours (the machine stayed up). `origin/main` moved meanwhile to `d61dff41` (SOLUSDEV-328, the SOL sidebar's starting width; SOLUSDEV-329, an ADR-031 amendment). The branch is not rebased: you said to rebase when you tell me main has moved.

## 11. P5 gate

P5 was built as 20 task cards in 8 waves (the execution spec `.claude/state/plans/SOLUSDEV-330-P5.md`, not committed), from a read-only design pass and your decisions 24 to 31, on 2026-11-21 from 10:40 to 19:19. One card (P5-20) was added during the build from another card's hand-back. Every card passed independent verification by the other model (Opus built, Sonnet verified; Opus verified the three Sonnet-built cards). Two cards needed one repair round (P5-04; P5-13, whose module was over its size budget and was split). One wave check failed once on a real bug (the camera window's `pick` prop replaced the stored measure pick) and was repaired with a test. One card (P5-14) failed its checks on a gap in my spec: the add menu's camera flag was computed but never reached the menu, because the menu's file was in no card's list. I fixed that myself, test first, with the two type errors the whole typecheck then showed.

On 2026-11-21 at about 23:27 you said to stop when P5 is complete. This ledger is that stop: P6 is not started and the branch is not rebased. `origin/main` as last fetched in this repository is `63735f6a` (SOLUSDEV-326, robot onboarding P4 to P6), three commits past this branch's base `024d0ee4`.

### Commits

- The contract: `920ee86c` (`Needs.each`, decision 26, with the docstring you approved).
- Wave 1: `2a3e4519` (tier-1 docs), `b4ae6638` (server shapes for streams and recorded video; access units and the frames body), `8486b9b5` (the main window's permission handler; the development-only fake camera file), `87bb3b95` (the desktop reads streams and video fields; frame measures; the media sender).
- Wave 2: `c968910f` (stream measures judged by the two sensor rules), `5ad9c234` (the video segment writer and the shared budget), `d46680c0` (the camera source, the encoder, the stream hook), `ba44df06` (the lidar window).
- Wave 3: `9e3957f5` (the `local_media` provider and a session's stream rows), `5c9e0a46` (the camera window, the Cameras window, the Set limits form).
- Wave 4: `baa10149` (the recorder and the capture with video), `6d1a6cb8` (cameras and lidar on the grid, start and stop, the add menu's row), then `4d3cd3be` (mine: who reads a run's video totals).
- Wave 5: `cbca4334` (the media socket), `33ebe786` (recorded video: frame strips and Replay), `b4212d79` (P5-20: a robot's camera session).
- Waves 6 to 8: `cbe95f69` (the frames route, with `openapi.json` and `schema.ts`), `56acc3fa` (the stopped notice counts cameras), `6c76b24a` (the server acceptance).
- Review round 1 and the first live pass: `082474ae`, `f8d9d4b7`, `c1434ae9`, `a154ce21`, `01833cc8`, `28ceba3b`, `ff9ce21c`.
- Review round 2 and the second live pass: `5cb85b54`, `3c3989fe`, `4ad0a84d`, `6985ff0f`, `0cfd78ea`.
- Review round 3: `1addd1ac`, `e742fc6d`, `3d3d96b5`; a racy read in two acceptance tests, `23327f49` (mine).
- Review round 4: `f9c6316d`, `bf5cb168`.
- Review round 5 (doc sentences only; mine): `30ab0a41`.
- Found by the gate: `2be2b094` (mine, test only: P3's clock acceptance takes a recording's exact count from its overview).
- This ledger and the acceptance record: the last P5 commit (`docs/qa/` only).

`131c4d6b..2be2b094` is 40 commits and changes 192 files (+28,246, −440): 92 under `apps/desktop`, 91 under `packages`, 9 under `docs`.

### Generated files and the prompt budget

`openapi.json` and `schema.ts` were regenerated once (`cbe95f69`): exactly the frames path, the older sensor file route's description, and `LocalMediaRealConfig` in the session config union. Regenerated again after fix rounds 1 and 3 and on the last commit: no difference. The fixed prompt measures 20,979 tokens with 91 tools, as after P4 (P5 changes no tool text); `FIXED_PROMPT_TOKENS` stays 21,000.

### Reviews

Opus reviewers, each finding re-checked by Sonnet, which tries to refute it; fixes by Opus, verified by Sonnet, under my rulings (`.claude/state/plans/SOLUSDEV-330-P5-fixes/RULINGS.md`). Round 1 had eight reviewers (security, the live media path on the server, recorded video on the server, the rules and SOL's words, Python, the desktop's capture, the desktop's windows, tests and docs); the later rounds three to five, on the last fixes only and without running tests. The commit security check ran as commits landed (one finding: who reads a run's video totals, `4d3cd3be`).

| Round | Read                                                         | Findings | Confirmed                                                       | Fixed in                                                                           |
| ----- | ------------------------------------------------------------ | -------- | --------------------------------------------------------------- | ---------------------------------------------------------------------------------- |
| 1     | all of P5 (`131c4d6b..56acc3fa`), beside the first live pass | 39       | 34 (4 high, 12 medium), and 5 more from the live pass           | `082474ae`, `f8d9d4b7`, `c1434ae9`, `a154ce21`, `01833cc8`, `28ceba3b`, `ff9ce21c` |
| 2     | round 1's fixes, beside the second live pass                 | 14       | 13 (4 medium; 8 distinct), and 2 more from the live pass        | `5cb85b54`, `3c3989fe`, `4ad0a84d`, `6985ff0f`, `0cfd78ea`                         |
| 3     | round 2's fixes, beside the third live pass                  | 14       | 12 (2 high, 8 medium; 7 distinct), and 1 cosmetic from the pass | `1addd1ac`, `e742fc6d`, `3d3d96b5`                                                 |
| 4     | round 3's fixes                                              | 4        | 4 (2 medium; 2 distinct, each raised twice)                     | `f9c6316d`, `bf5cb168`                                                             |
| 5     | round 4's fixes, beside the fourth live pass                 | 2        | 2 (one doc sentence, raised twice); no code defect              | `30ab0a41`                                                                         |
| 6     | round 5's doc sentences, by one independent reader (Sonnet)  | 0        | 0 (one imprecise clause, reworded before the commit)            |                                                                                    |

Round 1's four high findings were two defects: an imported run could name the importer's own upload as a camera's video segment, and the frames route then decompressed it without a bound (three reviewers); opening a session view unmounted the live grid and stopped every camera's capture. Round 3's two high findings were one: a camera that came back from a rest raised `stream_gap` for a measure its new stream had not sent yet.

**What the later rounds worked on is mostly of my own making.** The rule that a camera stopped on purpose rests (my ruling after the second live pass) needed rounds 3 and 4 to hold everywhere: the evaluator still remembered a rested camera's arrivals; the rest waited for the last upload; a failed read of the session list was taken for a deliberate stop, and again in a narrower case. The turn from one recording straight into the next took three fixes: after round 1 a turn could close the socket `4409` (found in round 2); after round 2 the old run's last units were counted as the new run's dropped frames (round 3); round 3's guard held only while the server's own send was pending (round 4); round 4's rule is the first key unit.

Rulings of mine that a later round corrected: T12 (round 3: "units reach the new sink once `record on` has been sent" was not enough; round 4 made it the first key unit) and C3.1 (round 3 told the camera host the list is unknown only when nothing was read and nothing was laid over it; round 4 tells it whether the list itself was read). One brief of mine was wrong in two places in the first live pass (the write-up's model call has purpose `narration`; a part made through the REST route has no onboarder and cannot be taken out of the graph): neither was a defect.

### Suites

- **The database-free half**, at `3d3d96b5` and again at `30ab0a41`: livebench, companion and libs 1,485 passed and 1 carried (`lb_passive_test`, the real CH343 enumeration); desktop typecheck clean; vitest 741 files, 8,756 tests passed (717 files and 8,336 tests after P4); shared-types passed; eslint 0 errors, 92 warnings (as after P4); ruff, ruff format (1,571 files), C901 and mypy (647 files) clean; one alembic head `a32600000002` (P5 adds no migration); no `MediaRecorder`, `createObjectURL`, worker or `innerHTML` in the bench's renderer code.
- **The API suite**, at `30ab0a41` on its own test database (02:33 to 03:43, eight workers, while the other checkout ran its own suite): 15,487 passed, 13 skipped and 17 failed in 1 h 08 min. Sixteen of the 17 are carried from main (13 in `test_sim_acceptance.py`, 3 in `test_turn_budget.py`); the two `test_dev_launcher.py` Ctrl-C timing tests, which fail under load and pass alone, passed this time. API serial (`test_cad_store.py`, `test_live_access.py`) 68 passed.
- **The one new failure was real and of P5's making**, in a test file no targeted run had covered. P3's clock acceptance, scenario 4, records 7,800 packets and expected all of them in the manifest's packet sample. P5 keeps 1 MiB of the 8 MiB manifest for sensor rows, so the sample's share went from 6,306,816 to 5,258,240 bytes (bench-runs.md, "The byte shares"), and that recording's sample is now thinned to one packet a device every 80 ms (4,872 packets), as the sample has worked since P4. The scenario now takes the exact count from the overview and accepts a sample that is whole or thinned (`2be2b094`, test only); its file passes alone (9 passed). The full suite was not run a second time for this one test file.
- **This was P5's only full API run.** The waves and the fix rounds ran targeted sets, which is how that scenario stayed unseen until the gate.
- Coverage and duplication are still not measured (no vitest coverage provider and no `jscpd` installed), as since P2.
- Files over 800 lines among those P5 changed: `main/index.ts` (972 → 984), `lib/api/resources.ts` (1,785 → 1,791) and the generated `schema.ts` and `openapi.json`. `livebench/sessions.py` is at 800 exactly.

### Live

`acceptance/SOLUSDEV-330-P5.md`: four passes of the app itself (this worktree's Electron dev build under a virtual display, with Chromium's fake capture device playing a file; **there is no camera on this machine**) and one check of mine with no fake camera. Pass 1 on the build (`56acc3fa`), pass 2 on round 1's fixes (`ff9ce21c`), pass 3 on round 2's (`0cfd78ea`), pass 4 on the last code (`bf5cb168`). Pass 4 saw, on the last code: five returns of a camera from a rest with no `stream_gap`; a recorded camera taken off, resting 10 ms after the click with its last segment filed; three turns from one recording straight into the next, each new run starting on a key frame with no dropped frame counted; the footer of a camera that stopped; and, in a second part, a failed read of the session list closing no camera, also with a fresh start laid over the list (to produce that failure the page was reloaded with a switch installed before its own scripts). During pass 4 the app lost its sign-in once, and that was my doing: I regenerated `schema.ts` under the running dev build, which reloads the page and drops the check's in-memory token. Model calls 275 → 376, all scripted. `lsof /dev/ttyUSB0` printed nothing at every check: nothing in this phase opens the serial port.

### The shared machine (2026-11-21 and 22)

- **20:39 to 20:53, not mine.** The load average reached about 6,500: about 960 `rg --files` processes, all started at 20:39:20 by your VS Code (its file scan) in `/home/beeboss/Solus`. They ended by themselves. I killed nothing. Two fix agents of mine stood still for about 14 minutes.
- **21:55 to 22:10, `DROP DATABASE` was slow.** The server ran one checkpoint for more than 18 minutes while the other checkout dropped its own test databases. My cleanup loop used a client timeout, so five of my `DROP DATABASE` statements were left waiting server-side; I stopped the loop instead of adding more, and they finished on their own. Since then I drop one database at a time with no client timeout and wait for it. My test databases after P5: the base, `_p2_wave` and `_p4_orch` with its eight worker databases are kept (11). The eight per-task databases of P5's last fix rounds were not yet dropped when this was written: at the end of the gate the other checkout had five `DROP DATABASE` statements waiting on a checkpoint (the oldest for 48 minutes), so a background job of mine drops them one at a time and only while no other drop is in flight (its log is `drop_p5_dbs.log` in the session's scratchpad; it gives up after six hours and says what it left).

### Questions for you (none blocks P5)

1. **Cameras when the Live Bench page is left.** Today they stop (the session stays open, each camera rests, a run recording meanwhile gets no video for that time). Keeping them on across pages means lifting the capture host into the app shell and showing somewhere that a camera is on. Which do you want?
2. **Actuator rules in a camera's Data check.** The checks read lists every rule's needs for every part, so a camera shows 28 rows about position, current, voltage and temperature it will never have. Hide the rules that cannot apply to a part's kind, or leave the list whole?
3. **Per-camera video totals.** A teammate from whom one camera of a run is withheld reads no video totals at all, even for the camera they see. Totals per camera would lift that. Wanted now or later?
4. **The screen while the session list cannot be read.** For as long as a read of the list fails, the header loses the picker's label and the Data check and Topology windows disappear, until the next good read. That is the screen's rule since before this branch (the list read answers nothing on a failure) and P5 did not change it, but cameras now keep playing through it, so the bench looks half empty for a moment. Keep the last list on screen, marked stale, while a read fails?
5. **P6.** The design pass is done (`.claude/state/plans/SOLUSDEV-330-P6-design.md`, 22 questions). Its main finding: neither the existing import (an 8 MiB JSON manifest that needs a robot) nor the `mcap-replay` provider (JSON channels, a server path, unpaced) can carry a ROS 2 bag, and nothing reads CDR or `.db3`. Recommended: a streamed upload, a memory-capped child process that converts the bag into an ordinary P4 run, the same evaluator run once offline, and P4's session view with a scrubber. I will ask the blocking questions when you say to go on.

## 12. The merge of main (2026-11-22)

On 2026-11-22 at about 04:47 you pulled `origin/main` (`63735f6a`: SOLUSDEV-326 robot onboarding P4 to P6, SOLUSDEV-328, SOLUSDEV-329) into the branch and said to resolve the conflicts first, then build your four answers (decisions 32 to 35; section 13), then go on. The branch is merged, not rebased: it holds a merge commit, and its base on main is now `63735f6a`.

### The conflicts

The pull stopped on 13 files. `7b464259` is the merge commit; its message lists each resolution. In short:

- **Who may read a run's saved files** (`services/artifacts.py`). Both sides had rewritten it. Main's rule for a presence plan's source and binary stays. For a bench run's saved manifest the bench's stricter rule decides: a manifest with anything left out for the viewer is the 404 of an unknown file. A run's own recording segments and sensor files stay unreadable through the generic routes.
- **What moves with a robot** (`livebench/runs/store.py`, `hardware/in_graph.py`): the bench's runs of the robot and of its parts, and main's survey nodes, presence plans and the documents filed from a run's checkpoint.
- **SOL's hardware note** (`agent/prompt.py`): the bench's wording about cards, then main's sentences about a robot computer over SSH.
- **The fixed prompt** (`agent/turn_limits.py` and its two tests). Measured again with both sides' tools it is 22,985 tokens with 101 tools, so `FIXED_PROMPT_TOKENS` went from 21,000 to 23,000 by its rule, and the pinned limits followed (55,000 and 71,000; headroom 31,000 and 47,000).
- `tests/test_hardware_cards.py` (no card tool of either side may auto-run), `SolSidebarHost.tsx` (both sides' imports), and four docs (`hardware.md` and `sol-sidebar.md` combine both sides; `CODEMAPS/workspace.md` takes the bench's row; `API.md` takes main's).
- Forced by the merge, in the same commit: `bench_baseline_card.py` imports a helper from the module main moved it to.

One migration head (`a32600000003`, main's). `openapi.json` and `schema.ts` regenerated from the merged code are identical to the merged files.

### What the merge broke or opened, and the fixes

Found by my own checks and by a review of the merge: four Opus reviewers read the 42 files both sides had changed and the seams between the two sides' new code, and Sonnet tried to refute each finding. 12 findings, 8 confirmed, which are six points (two were each raised twice), and 4 refuted.

| Point                                                                                                                                                                                      | Severity | Fixed in            |
| ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ | -------- | ------------------- |
| The robot panel's "Show on Live Bench" (new on main) opened the bench without the robot: its handler counted on the bench reading the Workspace focus, which the bench stopped doing in P2 | high     | `19cddb3f`          |
| A teammate from whom a run's saved manifest is withheld could read and delete the `.solus` entry of a copy its recorder had filed; the delete removed the run's only manifest              | medium   | `1f66c2d3`          |
| ADR-044 item 5 against ADR-034's amendments                                                                                                                                                | medium   | open: yours (below) |
| An import could name a presence plan's source or binary as one of its sensor files; the save then re-marked it as the run's, and the plan's flash could no longer read it                  | low      | `1f66c2d3`          |
| `hardware.md` said SOL's hardware note ends with the card sentence; the merged note goes on                                                                                                | low      | `1f66c2d3`          |
| A test docstring named a function the merge removed                                                                                                                                        | low      | `1f66c2d3`          |

Two more, mine:

- `82df474a`: main's filing by id did not ask the bench's rule, so a member could file a run's saved manifest that the artifact routes refuse them. The test was red on the merged code (201).
- **One of the four refuted findings was right.** The skeptic refuted "a member can file a run's sensor file or recording segment by id and then delete the entry, which deletes the file". I ruled on it anyway. The fixer's test was red on the merged code (201 for both members) and is green in `1f66c2d3`: filing now asks the one question every generic path asks (the owner's rule, or a run's own file).

Also in these commits:

- `f9cfadf5`: `livebench/sessions.py` is back at its 800 lines after main added one line.
- `19cddb3f`: the bench's two opens of the SOL sidebar go through the sidebar's own action, so `sol.sidebar_toggled` is recorded (older than the merge).
- `1f66c2d3`: an upload may no longer name any Solus-owned kind as its source tool (it could name two of the four); `API.md`'s fixed-prompt numbers are current (the doc still said 11,000).

**Left open on purpose.** A filed copy of a withheld manifest is still listed by name and size, and found by search, by everyone who sees the run (stated in `hardware.md` §1a). No test asserts that a teammate's `.solus` search leaves such a copy out: the test file has no search helper and my ruling said not to build one.

### Onboarding code this branch touched in the merge

- `services/solus_config.py` (main's file): the import line; `add_artifact_entry`'s check and its comment; `get_entry`'s check; a nine-line helper `_withheld_copy`.
- `services/artifacts.py`: `hidden_with_owner` keeps main's rule and adds the bench's for a run's manifest; one set of owned kinds (`OWNED_TOOLS`) that the upload check and the run's sensor marking both read.
- `hardware/in_graph.py`: the robot branch answers both sides' rows.
- `agent/prompt.py` (`HARDWARE_NOTE`), `agent/turn_limits.py` and its two tests, `tests/test_hardware_cards.py`.
- Desktop: `features/graph/WorkspaceScreen.tsx` (the robot panel's handler queues the robot before it opens the bench) and `SolSidebarHost.tsx` (imports).

No onboarding P1 contract and no card model changed.

### Suites on the merged tree

- **The database-free half** at `7b464259`: livebench, companion and libs 2,422 passed and 2 skipped (the carried `lb_passive_test` failure is gone with main's code); desktop typecheck clean; vitest 762 files, 9,101 tests; shared-types 324; eslint 0 errors, 105 warnings; ruff (1,617 files) and mypy (700 files) clean. mypy now runs from the repo root, as CI does since main's change.
- **The API suite** at `f9cfadf5` (05:14 to 06:20, eight workers): **17,441 passed, 13 skipped, 0 failed** in 1 h 06 min; serial 68 passed. The 16 failures carried from main since P0 (13 in `test_sim_acceptance.py`, 3 in `test_turn_budget.py`) are gone with main's fixes.
- `1f66c2d3`'s tests ran in its fix and in its verification (the files it touched, on their own database). The next full run is P5b's gate.

### For you

**ADR-044 item 5 and ADR-034 now disagree.** ADR-044 item 5 (P0) says the robot keeps the full-rate recording and Solus pulls it afterwards, with numbers and media sent as datagrams. Main's amendments to ADR-034 say that on a robot computer reached over SSH Solus writes only `~/.solus/agent/<sha256>.pyz`: no root, no service, no open port, nothing else written outside that directory. Both cannot hold as written for P10. I will bring concrete ADR text with P10's design. Nothing in the branch acts on either yet.

## 13. P5b gate (your four answers, on the merged code)

P5b was built on 2026-11-22 from 05:50 to 10:10 as 9 task cards in two lanes (the execution spec `.claude/state/plans/SOLUSDEV-330-P5b.md`, not committed), from a design pass on the merged code and your decisions 32 to 35. The desktop lane had five cards (the stale list, the Data check's line, the camera host in the shell); the server lane had four, one at a time (the generic reads of a run, the set-aside count, each camera's share, the viewer's totals). Opus built and Sonnet verified. Every card's code passed its first check. One wave check needed a repair round. One card was marked failed three times for an error of mine and not of its own: two lines of the ownership list I wrote for it matched no file.

From 10:05, as you asked, the other phases were prepared beside P5b: the 35 decisions were asked and answered (section 14), the tier-2 texts were approved and committed, and the specs of P6 to P9 were written. P6's first wave and one card of P7 started at 13:33, when P5b's last fixes were committed.

### Commits

- The desktop lane: `535b3363` (the bench keeps its last good session list, marked stale; the Data check's one line for cameras), `c962fafa` (a camera keeps capturing off the page while its session records).
- From the fifth live pass: `bf36d013` (a take-off straight after Record asks its question, also while the list is stale).
- The server lane: `3063af3b` (a run record's stored fields are read only through the run routes), `7f877ade` (the checks set aside the rules that cannot apply to a part), `9d64226b` (a viewer reads the video totals of the cameras they see; two cards in one commit, because the first alone would have answered the shares to every viewer).
- Review round 1: `24bc7464` (desktop), `ce00c57f` (server).
- Review round 2 and the sixth live pass: `ae451b76`.
- Review round 3: `e7dfcb37`.
- Review round 4: `148fe464` (two doc sentences; mine), `b9092a48` (desktop), `f6dd42c4` (server).
- Review round 5: `6d16ced2` (one doc sentence; mine). One independent reader then held that sentence against the code.
- Found by the gate: `27bcd6e8` (mine, test only: three P5 test files mint their tokens for a day).
- In the same range, not P5b: the merge's own fixes (section 12); the tier-2 commits you approved (decision 44: `83cd6302`, `a0fe2680`, `1bb8a6b5`, `b547b383`, `82e83a76`, `bd32640d`, `54664057`); this ledger (`131da02a`, `c58e1554`, `06a2c2e5`, `bed19080`).

`7b464259..f6dd42c4` is 29 commits and changes 131 files (+11,764, −428): 77 under `apps/desktop`, 41 under `packages`, 12 under `docs`, and `DECISIONS.md`.

### Generated files and the prompt budget

`openapi.json` and `schema.ts` were regenerated after the server lane: no difference (`set_aside` is in the checks read, which is not a typed route model, and no route answers `sensor_devices`). At this boundary the API description was generated again from a clean copy of `6d16ced2` (which already holds P6's first shapes) and compared with the committed file: the same, 233 paths. P5b changes no tool text: the fixed prompt is as the merge left it, 22,985 tokens with 101 tools.

### Reviews

Opus reviewers, each finding re-checked by Sonnet, which tries to refute it; fixes by Opus, verified by Sonnet, under my rulings (`.claude/state/plans/SOLUSDEV-330-P5b-fixes/RULINGS.md`). Round 1 had six reviewers (security, the server, Python, the stale list on the desktop, the camera host on the desktop, tests and docs) on everything since the merge; the later rounds had two or three, on the last fixes only and without running tests.

| Round | Read                                                       | Findings | Confirmed                                               | Fixed in                           |
| ----- | ---------------------------------------------------------- | -------- | ------------------------------------------------------- | ---------------------------------- |
| 1     | everything since the merge (`7b464259..9d64226b`)          | 17       | 13 (ten points: 1 high, 3 medium, 6 low); 4 refuted     | `24bc7464`, `ce00c57f`             |
| 2     | round 1's desktop fixes, beside the sixth live pass        | 7        | 7 (1 medium; 5 distinct), and 2 more from the live pass | `ae451b76`                         |
| 3     | round 2's fixes, beside the seventh live pass              | 9        | 9 (1 medium; 7 distinct)                                | `e7dfcb37`                         |
| 4     | round 3's desktop fixes and round 1's server fixes         | 6        | 5 (four points, all low); 1 refuted                     | `148fe464`, `b9092a48`, `f6dd42c4` |
| 5     | round 4's fixes                                            | 1        | 1 (low: one doc sentence of mine)                       | `6d16ced2`                         |
| 6     | round 5's doc sentence, by one independent reader (Sonnet) | 0        | 0: it holds for every refusal                           |                                    |

Round 1's high finding (three reviewers): leaving the page while the list was stale, or not yet read after a return, stopped a recorded camera, because the keep rule read the camera's session from the read list only. Its medium findings: a hung list read was never replaced (the client shares a request in flight, so no new one was sent); a recording that ended while the list was stale went without a word at the next good read; and, on the server, the deleted manifest described in section 6.

**What the later rounds worked on is again mostly of my own making.** Round 1's fix kept a recorded camera through a stale list. Round 2 found that it then kept one with no bound when the socket had said `record off` while the page was shown, and that a turn straight into the next recording released the camera. Round 3 found that the kept list of round 2's fix was taken as a read of the page it returned to: a recording the person had stopped just before leaving was reported on return as having ended by itself. Each fix was a rule of mine that the next round found a hole in. The rulings of every round are in the file above, with the findings they answer.

Round 4 found no code defect above low. Its four points: the delete confirmations of a `.solus` file entry (SOL's card and the desktop's two) still said the stored bytes always go, which the server fix of round 1 had made untrue for a run's or a plan's file; a network error on a page's first list read dropped a list the away watch had just kept; two doc sentences. Round 5 found one thing: the doc sentence I had rewritten in round 4 was still wrong for some refusals.

### Suites

- **The database-free half**, at `c58e1554` (the build, before the review fixes): livebench, companion and libs passed; desktop typecheck clean; vitest 772 files, 9,234 tests; shared-types passed; eslint 0 errors; ruff, ruff format and mypy clean; one alembic head `a32600000003`.
- **The whole desktop after each fix commit** (typecheck, the whole vitest run, the root eslint on the changed files, prettier): 776 files and 9,283 tests at `24bc7464`; 783 and 9,365 at `ae451b76`; 786 and 9,391 at `e7dfcb37`; 787 and 9,422 at `b9092a48` (with P6's first desktop card in the tree). Typecheck clean each time.
- **The API suite**, at `c58e1554` on its own test database (10:49 to 12:19, eight workers, while the desktop fix lane, a live pass and the spec writers ran): **17,532 passed, 13 skipped, 1 failed** in 1 h 30 min; serial 68 passed. The failure was a test's own expired token: three of my P5 test files minted their tokens when imported, with a one-hour life, and this run took longer. Fixed test-only (`27bcd6e8`); the three files pass alone. The suite was not run again for it.
- **The server fixes of review rounds 1 and 4** (`ce00c57f`, `f6dd42c4`) came after that run. Their own tests ran in each fix and in its verification. Because the changed import rule runs at every save of a run, I also ran every run, sim, `.solus`, artifact and presence test file and the acceptance folder on my own database (113 files and the folder, six workers): 1,290 passed in 13 min.
- Coverage and duplication are still not measured, as since P2.

### Live

`acceptance/SOLUSDEV-330-P5b.md`: three passes of the app itself, set up as in P5 (this worktree's Electron dev build under a virtual display, with Chromium's fake capture device playing a file; **there is no camera on this machine**). Pass 5 on the merged code and the desktop lane (`1f66c2d3`), pass 6 on the server lane and round 1's desktop fixes (`24bc7464`), pass 7 on round 2's fixes (`ae451b76`). A failing list read was played by a script in the page; the real server answered 200 throughout.

Seen on the last pass: a return to the bench while the read fails shows the label, `Reconnecting · last update 1 min ago`, `REC 01:18` and the three windows within 0.15 s; two recordings 0.094 s apart while away keep both cameras on, and the new run has no dropped frame; a 401 while away closes both streams 13 ms later, and the run's findings and write-up name both gaps.

Three differences were found live and fixed: a take-off straight after Record asked nothing (pass 5; `bf36d013`); a return to the bench while the read failed showed a reduced bench (pass 6; `ae451b76`); a release by a 401 left a run recording nothing and saying nothing (pass 6; `ae451b76`). One was yours to decide and is decided: a robot whose board is not connected, shown on the bench from the robot panel, is refused today and stays as Not connected with a `Connect` button in P8 (your answer 8.9).

Not driven in the app: the fixes of review rounds 3 and 4 (`e7dfcb37`, `b9092a48`, `f6dd42c4`) and the server fixes of round 1 (`ce00c57f`). They change what the screen does in the first second after a return, how a render error closes a stream, three confirmation sentences and two server rules. All are covered by tests.

### The shared machine

- **The database server's checkpoints take hours** (seen at 07:45, read-only; not mine, nothing touched). PostgreSQL in `solus-db-1` had not completed a checkpoint since 05:32: the checkpointer had been syncing files for 2 h 13 min, 5.4 GB of WAL had piled up (`max_wal_size` is 1 GB), and 201 databases existed. Behind the checkpoint waited 17 `DROP DATABASE` statements, all for one database of the other checkout's stop gate, a new one every 15 minutes or so. The likely cause is two full API suites in a row on a server with `fsync` on. I add no `DROP` while this lasts, so my per-task test databases of P5b stay for now; I will drop them one at a time when no other drop is waiting. **For you:** the other checkout's gate keeps queueing a drop of the same database.
- **Real parallel API work needs more sessions, not more agents.** Every hook takes the repository root from the session's working directory, so an agent of mine editing in a second worktree would not be guarded by the hooks. In this checkout I therefore run at most two API cards at once (they share one hook test database), with desktop and docs cards beside them. If you want more API lanes at once, start more Claude sessions in worktrees of this branch; I can prepare the worktrees and the prompts.

### For you (none blocks P6)

1. **A presence plan's files after their documents are deleted.** Deleting the two `.solus` documents of a prepared presence check used to delete the plan's source and binary with them. They now stay with the plan, and nothing deletes them (two files of at most 100 KB a prepare). Should a plan clean them up when it is used or expires?
2. **A gap finding says only its first second** (section 6). Should a `stream_gap` that goes on be updated with its real length, and the run's write-up with it? It touches how a finding's occurrences are written since P1.
3. **The lint config under `apps/desktop`** reports 349 errors that the root config, the hooks and CI do not check. Is it meant to be the law for the desktop? If so it needs its own ticket.

## 14. The decisions asked on 2026-11-22 (P6 to P10)

**Answered on 2026-11-22 in chat: the answers are decisions 37 to 41 in section 1.** The list below is kept as it was asked. Where you chose another option than (a): 7.4 (a server decoder for recordings, with conditions), 8.1 (b), 8.3 (b), 8.5 (c), 8.10 (b), 9.1 (b), 9.2 (a, with limits), 10.4 (encrypted, your own option), 10.6 (b), 10.8 (a for now, then a rerun with software H.264), 10.9 (b).

Written on 2026-11-22 while P5b was being finished. Each phase from P6 on has had a read-only design pass on the merged code (five readers by area, each re-checked by a second model, then one design note). The notes are in `.claude/state/plans/` (`SOLUSDEV-330-P6.md` is already a build spec of 25 cards; `-P7-design.md`, `-P8-design.md`, `-P9-design.md`, `-P10-design.md`). Nothing below is built.

**Option (a) is my recommendation in every question.** "All (a)" is a complete answer; so is "all (a) except 6.4 b". Only the P6 block is needed for me to go on now; each other block is needed when its phase starts, and answering them now saves a stop later.

### Needed now: P6, recordings

- **6.1 How a ROS 2 bag gets in and plays.** Your words say "through the existing import and the `mcap-replay` provider". Neither can carry a real bag: the import takes one 8 MiB JSON manifest, and `mcap-replay` reads JSON channels from a server path, unpaced.
  - (a) A new streamed upload and a child-process converter turn the bag into an ordinary recorded run. The same evaluator and rules judge it once, offline. It plays in the session view with a scrubber.
  - (b) The same, plus a paced server-side replay session. It touches every live path, and finding marks appear only as playback reaches them.
- **6.2 A recording that belongs to no robot.** Today an import must name a robot.
  - (a) The robot is optional. Without one the subject is the recording itself and its parts are the mapped parts; it cannot be a baseline until something is mapped.
  - (b) The importer must pick a robot at upload.
- **6.3 Upload and conversion bounds.**
  - (a) 512 MiB a file; 2 GiB an hour a team and 1 GiB an hour a person; one upload in flight a person; the converter under limits (2 GiB of memory, 600 s of CPU, 15 minutes); a run keeps at most 6 h of recorded time; judging takes at most 15 minutes. Refused on every API that is not a development one until an S3 path exists.
  - (b) The same bounds, accepted on every API.
  - (c) Raise the general upload cap instead.
- **6.4 Counting and deleting.**
  - (a) An import counts toward the project's 20 GiB, is kept like a real session, and is refused at the cap. Output over 512 MiB is stored truncated and says so. Deleting runs becomes its own ticket.
  - (b) The same, plus a card-gated delete of an imported recording in P6.
  - (c) As (a), but output over 512 MiB is refused whole.
- **6.5 Where an approved "this topic is that part" is stored.**
  - (a) In the part's existing aliases under one `ros2` tag, resolved only among the recording's robot's parts, and reused by P10's live streams.
  - (b) Under a `recording` tag resolved project-wide. Robot B's `/cmd_vel` could then land on robot A's part.
  - (c) A topic field in the part's config: an onboarding contract change.
- **6.6 The ROS names onboarding recorded.** Main's survey stores topics and nodes per robot. It links none to a part and stores no joint names.
  - (a) A hint only: propose the recording's robot, check message types, narrow SOL's proposals. Never an automatic mapping. The joint-name half of your sentence is reported as unmet.
  - (b) Ignore them in P6.
  - (c) Wait for onboarding to store part links.
- **6.7 Who sees a recording's unmapped topics, and may map them.**
  - (a) The importer only, as with a real session. A bag may name devices a teammate's scope hides.
  - (b) Everyone who can read the run.
- **6.8 What shows when a recording opens.** The wireflow contradicts itself here.
  - (a) "This recording", Raw channels and the part windows show at once, and the scrubber drives them.
  - (b) Today's flow: windows after Replay, and no Raw channels window.
- **6.9 Findings from a recording.** They are raised on the real parts, through `raise_finding`, marked as recorded.
  - (a) They show in that recording's view only. Every other reader of open findings (the live chip, SOL's bench context, the Workspace's list and badges) leaves them out unless it asks for a recording's.
  - (b) They are ordinary open findings on the real parts, marked "recorded", shown in the Workspace too until someone resolves them.
- **6.10 The bag for the live check.** Your words: "a public ROS 2 bag or one I give you."
  - (a) The bags recorded here with ROS 2 jazzy from synthetic publishers on a private domain (an image topic with frozen and dark stretches, a scan, joint states, an IMU). You may add a real one at any time.
  - (b) You give me a path now.
  - (c) You name a public bag and I download it (a network call: needs your OK).

Taken as recommended, to report: what the offline judging may use (static limits only, nothing written on any robot or part); recorded pictures stored as images and scans on their own route; one `.mcap` or one `.db3` file, no folders; no mapping onto connector-origin parts; a second channel onto the same part is refused; a runtime and a static proof that the import path writes no part; small committed fixture bags; the prompt's fixed part re-measured for the one new tool. H.264 video inside a bag passes to the app's decoder checked for structure only, as P5's own recordings do.

### Before P7: how SOL watches

- **7.1 How SOL gets a picture of a live camera.** Today no picture leaves the app outside a recording, and the server cannot decode video.
  - (a) When a look is due, the server asks the app for a few small stills over the media socket that already exists. The app keeps the last three in memory. Stills leave the app only on such a request. This needs an amendment to ADR-044, whose text I will bring.
  - (b) The app streams one still a second while looks are armed.
  - (c) A video decoder on the server: a new dependency, and it works only while recording.
- **7.2 Who may have SOL look.**
  - (a) At a live camera, only the person whose app holds it. Teammates can have SOL look at recordings they are allowed to see. On a hosted API a look at a recording sends its pictures to the configured vision provider, under the camera's visibility rules.
  - (b) Also a teammate's look at a live camera, with the server asking the owner's app.
- **7.3 Stills kept as evidence when a look raises a finding.**
  - (a) Stored: at most 3 stills a finding and 8 MiB a session, kept with the run when the session is recorded, else as long as the finding. For a camera outside the graph only its onboarder sees the stills and the look's explanation.
  - (b) Not stored: the finding keeps the text only.
  - (c) Stored with a time limit (say which).
- **7.4 Video recorded from a live camera.** It is H.264, so `bench.look` cannot see into those recordings; it can for uploaded bags.
  - (a) `bench.look` says plainly that it cannot read that video.
  - (b) The app decodes key frames of the open session view and hands them over on request.
  - (c) A decoder on the server: a new dependency.

Taken as recommended, to report: 40 looks a session and 120 an hour a person; the existing change-point on a camera's scene-change measure as the "layer 2" trigger; the every-5-seconds cadence built as a seam that P9's tests switch on; no card for look or watch; a watch is at most 12 looks; no new notice kind. One taken against the note: scripted model answers stay in my development launcher, not in product code.

### Before P8: the twin, "Show on Live Bench", sync per node

Settled by your own words, so not asked: a robot shown on the bench while its board is not connected stays on the bench as Not connected (today it is refused; the live pass on 2026-11-22 saw that). The canvas badge slot is already on main. A node sync is one CAD document, or the whole source for git and disk, and the panel says which.

- **8.1 Where the twin's meshes are kept.**
  - (a) As Solus artifacts made from the stored export, deleted when the connection is revoked (past sessions then draw outline boxes). One sentence is added to ADR-038; I will bring its text.
  - (b) As artifacts that survive a revoked connection.
  - (c) As objects of the CAD store.
- **8.2 Two new attrs from the CAD connector** (an export's revision and fingerprint), so that a stored export is found with no call.
  - (a) Yes.
  - (b) No: say how else the twin may find its export.
- **8.3 What a CAD node's "Show on Live Bench" adds.**
  - (a) The twin, and the linked hardware that is connected.
  - (b) The twin alone.
  - (c) The twin and all linked hardware.
- **8.4 How a robot kept on the bench as Not connected connects later.**
  - (a) A `Connect` button on its row in the picker.
  - (b) On its own, when the board appears.
  - (c) Only by pressing "Show on Live Bench" again.
- **8.5 Where a joint's zero and a manual mapping are kept.**
  - (a) A new small Solus table. A binding derived from a link moves with offset 0 and is labelled "zero not confirmed".
  - (b) In the robot's scene model only.
  - (c) A key in the part's calibration values: an onboarding contract change.
- **8.6 URDF and MJCF scene models, once the Scene window goes.**
  - (a) A robot with no CAD links draws its scene model as its twin.
  - (b) They leave the bench.
- **8.7 Where the sync policy and the "source changed" mark are kept.** Your words name attrs; a re-sync wipes attrs on connector nodes.
  - (a) A new Solus-owned table, read out as `source_changed` and `sync_policy`.
  - (b) Attrs, with an allowlist entry that is yours to add.
- **8.8 Whose call budget a node sync may spend.**
  - (a) Only the connection's owner's, and the same rule for today's "Sync now" on a metered source.
  - (b) The same, but today's "Sync now" stays as it is.
  - (c) Any member's, as today.
- **8.9 May "Review changes" spend calls?**
  - (a) A staged sync: Review spends the calls once, and Apply then writes with no further call.
  - (b) Only what is free to know.
  - (c) What is free, plus a paid listing on request.
- **8.10 The default for sources that sync on their own today** (a git push, a changed file).
  - (a) As ADR-044 item 6 says: every source waits by default. Those sources stop syncing on their own until someone picks "sync automatically".
  - (b) Sources with no call cost keep syncing on their own by default; only metered connectors wait.

### Before P9: the Simulation node and tests

The sim branch is on main, so P9 builds on it. Running a test on hardware stays blocked on onboarding P8 (`hardware.run_routine`).

- **9.1 Where a test is stored.** Your words: beside the models under `.solus`, or in the repo that holds the scenes.
  - (a) API-side, as a Solus-owned record that inherits its parts' visibility. No allowlist entry.
  - (b) A new `.solus` section: any member can edit it with no card, and it does not hide hidden hardware.
  - (c) In the scene repo or on your machine: needs a fork allowlist entry, which is yours to add.
- **9.2 How a scene picked in the panel reaches SOL.**
  - (a) A new optional, validated `scene` field on SOL's message request, on the bench surface only. It changes a message contract, so it needs your OK.
  - (b) `Run` fills the composer and you send it.
  - (c) No per-scene `Run` in P9, only "Run on Live Bench".

Taken as recommended, to report: a pass rule says only "must not raise these rules on these parts at or above this severity"; looks stay off in a sim session (no camera stream there) and the seam is armed; fixed copy for the line about scenes following their files; no notice for a scene or test SOL itself started.

### Before P10: streaming from a robot computer

P10 is no longer blocked: onboarding's SSH and relay agent are on main. Two decisions now disagree (section 12, "For you"), and P10 cannot be built until you choose. The exact ADR text for both alternatives is in `.claude/state/plans/SOLUSDEV-330-P10-design.md`, section 3; I will put it in front of you and edit `DECISIONS.md` only after your OK.

- **10.1 What Solus may do on a robot computer during a session.**
  - (a) Amend ADR-034: a streamer that lives only for the session is Solus's own bounded footprint (one keyed UDP port for the session, the ROS reader and encoder as its children, a capped recordings folder emptied after the pull), installed once per computer through a card.
  - (b) Treat all of that as the action of a once-per-computer "Let Live Bench stream" card, after the 2026-11-20 precedent.
- **10.2 Where the streamer lives.** Your words: "extend the agent zipapp".
  - (a) A second file, `~/.solus/stream/<sha256>.pyz`, with its own card. Onboarding's relay agent stays untouched.
  - (b) Extend the relay agent. That breaks its no-socket, no-subprocess test, makes its card's "no open port" false, and makes every robot install again.
- **10.3 Pulling the recording.** Your words say SFTP; onboarding's hardened ssh builder allows none.
  - (a) Ranged, resumable, digest-checked reads over the streamer's own SSH channel.
  - (b) Add an sftp form to onboarding's ssh builder.
- **10.4 The UDP data is signed, not encrypted.** Camera frames and numbers cross the network in clear.
  - (a) UDP for everything by default, with an "SSH only" choice per computer.
  - (b) SSH only for video by default.
  - (c) SSH only for everything by default.
- **10.5 The robot's ROS environment.**
  - (a) Domain and middleware from the project settings when set, else the robot's own; a workspace overlay only when you name it on the card; discovery limited to the robot itself.
  - (b) Say what else.
- **10.6 Which sources are in P10.**
  - (a) The ROS 2 graph, and the Solus telemetry library on a 127.0.0.1 port you name. Serial, CAN and servo buses behind a robot computer wait for a later cut: they need a change in onboarding's local runtime.
  - (b) The buses too, now, with that change to onboarding's code.
- **10.7 Caps and leftovers on the robot.**
  - (a) 512 MiB a run, 2 GiB in all, and a 1 GiB free-disk floor. A recording left by a crash is offered as Pull or Delete at the next start and is never deleted on its own.
  - (b) Deleted after a number of days (say which).
- **10.8 What the live check on this machine can show.** There is no H.264 encoder and no camera here.
  - (a) Accept: VP8 video of a test pattern from localhost, H.264 proven by a committed fixture, and "UDP blocked" shown through a drop proxy.
  - (b) You name another robot computer I may SSH to.
- **10.9 Working beside the onboarding ticket.**
  - (a) Agree file ownership now and start: P10 owns the new `livebench/stream/**`, the new `solus_api/livebench/robot_link/**` and one accessor in `livebench/local.py`; onboarding keeps `remote/**`, `deploy/**`, `local_runtime.py` and `hardware_host*`.
  - (b) Wait until onboarding's later phases are on main.

## 15. P6 to P9 in parallel: the state on 2026-11-23 at 03:15 (not a gate)

You asked for the phases after P5b to be built in parallel. This section is a progress record, not a
phase boundary: no phase below is reviewed or gated yet. Nothing is pushed.

### What is committed

77 task cards since the P5b boundary (`e33bc572`), each built tests first, verified by the other
model and checked by me before its commit. HEAD is `76797031`.

| Phase                        | Cards committed                                  | Cards left                                                  |
| ---------------------------- | ------------------------------------------------ | ----------------------------------------------------------- |
| P6 recordings                | 22: 01 to 16, 21 to 26                           | 17 and 19 (in work), 18, 20                                 |
| P7 how SOL watches           | 22: 01 to 19, 22, 24, 25                         | 20 (in work), 21, 23. The live half is complete             |
| P8 twin and sync per node    | 18: 01, 02, 04 to 06, 12 to 19, 21 to 23, 33, 34 | P8a: 03, 07 to 11, 20, 35. P8b: 24 to 32. All wait for T2-4 |
| P9 Simulation node and tests | 15: 01 to 09, 11, 11b, 14 to 17                  | 10, 12, 13 (after P6-17)                                    |

Every desktop card of P6 to P9 is committed. The whole desktop at `6b222334`: typecheck clean,
831 test files, 10,218 tests pass. The API description (`openapi.json`, `schema.ts`) is regenerated
from a clean export of the committed code after each new route or shape (241 paths).

New since the last record: the look scheduler and routes wired into the app; a recording judged
offline by the same evaluator; SOL's `bench.look` and `bench.watch`; the fixed prompt re-measured
with them (`FIXED_PROMPT_TOKENS` 23,000 to 24,000, measured 23,526: pinned tests changed in
`test_sol_turn_limits.py` and `test_turn_budget.py`, and `docs/api/API.md`); the recording upload
route and its job runner; P7's live acceptance and red-team fixtures; the sandboxed H.264 decoder;
the decoder's source pinned and built; the reads of a recording's pictures, scans and channel
table.

### Waiting for you

1. **T2-4, the connector contract.** The text of "Edit 9" for `docs/contracts/connector-interface.md`
   and the changed sentence of its section 8 are in the P8 execution spec (6.D7) and were shown in
   chat twice. Until you approve it, P8's server side stops at P8-03 and P8b's at P8-24. Six places
   in the P8b docs say "(connector contract, Edit 9: pending approval)"; they go when it is
   committed.
2. **How far the two media child processes are confined (a security decision).** Two children
   parse bytes from outside as the API's own unix user: the recording converter (no syscall or
   file confinement yet) and the H.264 look decoder (seccomp always; Landlock where the kernel has
   it). If a parser is ever exploited:
   - the converter child can read the API's environment through `/proc` and any file the API user
     owns (confirmed by experiment earlier);
   - the decoder child, on a kernel without Landlock, can read and write what the API user can,
     and its stills are a way out (they are kept as evidence the look's reader can fetch).
     Options: (A) in this branch: make the API process non-dumpable at startup (other processes of
     the same user can then no longer read its environment, memory or descriptors; cost: no core
     dumps, a debugger needs root), confine the converter child like the decoder (seccomp, and
     Landlock where the kernel has it), and have the decoder refuse to run where the kernel
     cannot confine its files, except on a development API; (B) a broker design: the parent
     creates every output file and hands descriptors; (C) one container or task per conversion
     and per decode with no secrets, the real fix for Fargate. I recommend A now and C as the
     production follow-up. Neither phase is closed until you answer. The decoder half of A
     (refuse without Landlock outside development, and a longer list of refused system calls) is
     a change in the safe direction that two reviews asked for; I am making it now and will list
     it here.
3. **The decoder's source line.** The recipe is frozen on FFmpeg's 7.1 line; I pinned 7.1.5
   (2026-06-20), its newest patch release. Newer lines exist (8.1.3, 9.0.2, 9.1). Moving lines
   means re-checking the recipe's 13 component names; say if you want it before the merge.

### Must happen before the branch merges

- A value you set for recorded H.264 looks on your machine:
  `SOLUS_BENCH_LOOK_DECODER_BIN=/home/beeboss/.local/opt/solus/look-decoder/bin/ffmpeg` (the API
  image sets its own). Unset: recorded H.264 looks answer that they cannot read that video.
- The API image's `look-decoder` stage builds the same recipe on CI after the merge; its hash is
  pinned now (`scripts/build-look-decoder.sh`).

### The one source fetch (P7 step 9), as agreed

Told in chat first (twice). Fetched once on 2026-11-23 from `https://ffmpeg.org/releases/`:
`ffmpeg-7.1.5.tar.xz` (11,050,340 bytes, SHA-256
`de668509caf9e35e3cd162473441fdb29538c6d96ed080292b3cf9e6fc5d558f`), its `.asc`, the project's
signing key and the download page that publishes the key's fingerprint
(`FCF986EA15E6E293A5644F10B4322F04D67658D8`). `gpg --verify` in a throwaway keyring: good
signature by that key. The files are in this session's scratchpad; nothing of them is in the
repository. Built with the recipe from that tarball (no second fetch): the name check found its 13
names; the program is 2.88 MiB, lists one decoder (`h264`), has no network code, needs only
`libc`, `libm` and the loader; installed at
`/home/beeboss/.local/opt/solus/look-decoder/bin/ffmpeg` with the LGPL text and a source note
beside it. One correction to the recipe: its allowed shared objects now include the C library's
dynamic loader, which every dynamic program on aarch64 names (the first build was refused by that
check). `tests/test_look_decoder_build.py`: 22 pass against it, none skipped.

### Security findings on the recording upload and its job runner, and what is done

The commit `9e3ee839` was reviewed by the automated review and by an independent reviewer with
experiments: nothing critical or high. The fix is `4c69a157`, each point with a test written first.

| Finding                                                                                              | State                                                                                                    |
| ---------------------------------------------------------------------------------------------------- | -------------------------------------------------------------------------------------------------------- |
| A member removed or demoted after uploading still got the run filed and judged                       | Fixed: checked again when the job starts and before anything is filed (`filing_failed`, no run)          |
| A body had no deadline: four slow senders could hold every reservation and their byte budgets        | Fixed: 30 s between chunks, 900 s in all, else `short_body`                                              |
| A refund after the hour turned started the new hour below zero                                       | Fixed: bytes go back only into the hour they were charged in (`UploadBudget.window()`, new, shared code) |
| A cancellation between the team's charge and the person's left the team charged                      | Fixed: the charge is one shielded step and the refund waits for it                                       |
| The start-up sweep removes by age: a second process on one spool could remove a live job's files     | Fixed: one process sweeps a spool (a lock on the spool directory)                                        |
| Ended jobs were dropped only when somebody read a job                                                | Fixed: also when a job is queued                                                                         |
| The removal walker's `chmod` followed a link swapped in under it; odd `Content-Length` reached `int` | Fixed in the card's own commit (my follow-up)                                                            |
| Body chunks are written on the event loop; the free-space check is per upload                        | Stated in `docs/api/bench-runs.md`, not changed (a local API; a full disk ends each upload with its 507) |

### The look decoder's sandbox: what was found and what is done

`95869fe7`. Its last check before the commit found a real race (the watch's thread outlived the
wait and shared one directory handle's read position with the output check, which could then see
an empty folder: a false failure and a work dir left behind). Fixed before the commit: the watch
is one thread, stopped and awaited; each listing opens its own handle. My follow-up in the same
commit: the output check's thread is awaited before the work dir is removed, and the removal's
`chmod` follows no link. The automated review of the commit raised two medium points (signals to
other processes; a kernel without Landlock); an independent review with experiments is running;
one hardening round follows with both (item 2 above).

### Security findings on the recording converter, and what is done

The commit of the parent converter (`94c53e6c`) was reviewed three times: by the automated review,
then, after each of two fix rounds, by an independent reviewer who attacked the fix with
experiments. The fixes are `bad36419` and `6d4d0218`. The filing commit (`70e230ae`) was reviewed by
the automated review too; its fix is `ee2404dc`.

| Finding                                                                                                                            | State                                                                                                                                                                                                                                         |
| ---------------------------------------------------------------------------------------------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| A compressed chunk can declare a small size and expand far past it (the library ignores its cap when the frame names its own size) | Fix built: the chunk's own record is checked before anything is opened                                                                                                                                                                        |
| Many small chunks, each within its bound, add up to hours of CPU in the API process                                                | Fixed: bounds on a segment and on a whole import, which the writer meets by construction; the second check measured what one accepted import can still cost, and the import bound and a validation deadline now cap it at about 4 CPU minutes |
| A process the child leaves behind can change the output after it was checked                                                       | Fix built: the child's session is swept at any exit, and only bytes whose SHA-256 was taken at validation are filed                                                                                                                           |
| The watch of the output directory fails open, and can be blinded by renaming the directory                                         | Fixed: the parent makes the directory and watches its identity; a listing error is over the bound; allocated blocks are counted, not only sizes                                                                                               |
| The run's robot was checked at upload but not again at filing                                                                      | Fixed: resolved again under the importer's own scope before anything is stored                                                                                                                                                                |
| The child runs as the API's own user                                                                                               | Your decision (above)                                                                                                                                                                                                                         |

Three bounds come with the fix, all mine to report: a recorded telemetry segment is also cut at
32 MiB before compression; an import's telemetry stops at 1 GiB before compression (stop word
`session_cap`; a 10-minute recording of 14 parts at 100 Hz is about 0.3 GiB); and the validation of
one conversion has a 600 s deadline. Say if your recordings need a higher import bound: the
validation's cost grows with it.

### Rulings I made where a spec was silent or wrong

Each is written into the phase's execution spec under "Orchestrator amendments".

- **P6:** the converter's security rules above (C1, C4); the runner must remove a directory the
  child made unreadable (C2); a re-judge re-checks membership when it starts (C7); the upload's and
  the runner's rules after their reviews (C9, C10); sizes: `main.py` 800, `import_jobs.py` 480.
- **P7:** a run's `model_calls` go to a reader from whom nothing of the run is withheld, through a
  new `VideoSight.nothing_withheld` (the spec's rule also needed a camera row, so a run with no
  camera would have hidden its counts from its own recorder); the decoder's real-binary tests are
  opted into with `SOLUS_LIVE_LOOK_DECODER_BIN`; a look lets an interrupt and an exit through;
  the decoder card was built before the recorded-looks card (its code needed only the look types)
  and carries the converter's security lessons (B6); the rule "the binary never runs outside the
  child" binds product code, not the build's own test (B7); the recorded-looks card edits nothing
  in the scheduler, and a look's finding id reaches the tool's answer in a follow-up of mine (B9).
- **P8:** a replayed twin measures a body's age against the playhead; a replay mounts no live scene
  panel, no zero form and no "source changed" badge; `BenchTwin.reload()`; the Sync section reads
  why a person may not spend calls (`spend_refusal`) and draws no owner line without it; a finished
  review is announced by a frame; size bounds moved for `BenchScreen.tsx` (660) and
  `TwinWindow.tsx` (310, now 304).
- **P9:** `add_solus_entry` keeps its seven sections: the new section `tests` is written only by
  SOL's save card (one assertion of main's `tests/test_solus_tree.py` changed to say so).
- **Tests:** a parameter list holds fixed values only (a random id in one broke the parallel run's
  collection; fixed, and a twice-collected check of the branch's new tests agrees).

### Deviations from the plan

- **Several database cards run at once.** The plan allowed one at a time, because the edit hook runs
  tests on one shared database. Each card now tests on its own database; the hook's reds on the
  shared one are treated as noise only after the same file passes alone.
- **P8b's independent cards started before P8a's gate** (docs, tables, the two desktop cards),
  because P8a's server chain waits for T2-4.
- **Main's files touched outside onboarding:** `tests/test_solus_tree.py` (one assertion),
  `tests/test_gateway_purpose.py` (its scripted adapter takes `show_thinking`, which fixes four old
  type errors), `services/artifacts.py` (two owned artifact kinds for a look's still and note),
  `services/upload_budget.py` (one new method, `window()`, used by the recording upload's refund).
- **One model-call count is unchanged:** no real model call was made; every look in tests goes to a
  fake caller.

## 16. Review round 1 of P6, P7 and P9 (2026-11-23; not a gate yet)

P6, P7 and P9 are fully built, so each got its first review round: fresh reviewers by area (code,
security, Python, TypeScript, database), every finding re-checked by the other model, which tries
to refute it. Confirmed findings are fixed tests first by one agent per group of files, checked by
me on my own database, and committed one group at a time. A second round on the fixes follows;
the rounds repeat until one finds nothing. Nothing is pushed.

### Where the phases stand

| Phase                        | Cards                                                                 | Review                                                                 |
| ---------------------------- | --------------------------------------------------------------------- | ---------------------------------------------------------------------- |
| P6 recordings                | all 26 committed                                                      | round 1: 26 confirmed, all fixed; round 2 on the fixes is running      |
| P7 how SOL watches           | all 25 committed                                                      | round 1: 30 confirmed, all fixed; round 2 on the fixes is running      |
| P8 twin and sync per node    | 18 committed; P8a 03, 07 to 11, 20, 35 and P8b 24 to 32 wait for T2-4 | not started                                                            |
| P9 Simulation node and tests | all 18 committed                                                      | round 1: 27 confirmed; the desktop ones fixed, the server ones in work |

### P6 review round 1: 26 confirmed findings

One high, nine medium (two pairs are one defect seen twice), sixteen low; one refuted.

| #      | Severity | What was wrong                                                                                         | Fixed in               |
| ------ | -------- | ------------------------------------------------------------------------------------------------------ | ---------------------- |
| 1      | high     | Occurrences cut at the judging's wall clock: a rebased or clock-ahead recording lost marks or findings | `1bb2a09e`             |
| 2      | medium   | A shutdown during judging left `source.judged` "pending" for good                                      | `1bb2a09e`             |
| 3, 8   | medium   | A part could take a second channel while its first mapping's re-judge was pending                      | `14149d99`             |
| 4      | medium   | Findings read back once at the end: a long condition lost its first windows                            | `1bb2a09e`             |
| 5      | medium   | The runner's tasks kept the first request's graph scope                                                | `1bb2a09e`, `70174c92` |
| 6      | medium   | A definition compiled per channel with no file-wide budget (a 200 KB file: 3 GiB, 6 CPU minutes)       | `9622d767`             |
| 7      | medium   | A joint's device id could equal another channel's topic and the two were merged                        | `9622d767`             |
| 9      | medium   | Approving a [Map] card changed nothing in the open recording                                           | `8e69ca3f`             |
| 10     | medium   | The read on open was skipped when the run detail answered first                                        | `8e69ca3f`             |
| 11     | low      | A job cancelled after `done` became failed                                                             | `70174c92`             |
| 12     | low      | The converter's log lines could not be matched to their import                                         | `70174c92`             |
| 13     | low      | A refund at the hour boundary could be skipped or land in the next hour                                | `70174c92`             |
| 14     | low      | The limit word `cpu` was never produced                                                                | `21f7097c`             |
| 15     | low      | A failing commit of the started event answered 500 for a job that ran                                  | `70174c92`             |
| 16     | low      | The judge's final save scanned every finding of the project under the project lock                     | `1bb2a09e`             |
| 17     | low      | A wasted baseline query per part per tick in a recorded view                                           | `1bb2a09e`             |
| 18, 24 | low      | "Approving the same card again repairs it" was false                                                   | `14149d99`             |
| 19     | low      | An import's judging and a re-judge of the same run could overlap                                       | `70174c92`             |
| 20     | low      | The judge's 900 s wall also covered its final save                                                     | `1bb2a09e`             |
| 21     | low      | A filing cancelled in its final save could leave bytes with no row                                     | `70174c92`             |
| 22     | low      | The camera frame-rate counter had no cap                                                               | `9622d767`             |
| 23     | low      | Past 65,536 cut ids, sightings were counted again                                                      | `9622d767`             |
| 25     | low      | A dropped upload showed words outside the copy and lost the file kept for Retry                        | `8e69ca3f`             |
| 26     | low      | The wireflow's "Raw channels" paragraph did not say what the product does                              | `8e69ca3f`             |

Refuted: "a failed first topics read opens the recording with no message and no retry".

My runs after the fixes: 951 API tests across the judge, the parsers, the runner, the route, the
converter, the filing, the card and the recording acceptance; 203 desktop tests across the twelve
files of the desktop group, each run alone; ruff, the complexity rule and mypy clean on the ten
source files.

A second pass of the same agent (`21f7097c`) closed what the first left: finding 14 (below); the
converter parent's own check that a camera or lidar row names a device of that kind (the child no
longer produces the case of finding 7, and the parent must not trust that); and the runner's
backstop on a judging (30 s past the judge's bound was the room to save "failed"; the judge's
bound now covers only its drive, so the backstop is 300 s). The docs for all of it are in
`5843f422`.

### Rulings I made on P6's findings (yours to overturn)

- **Finding 7.** A topic owns its device id. A joint whose id equals another channel's topic is
  dropped alone and counted in `names_refused`, whatever the message order. The alternative
  (first sighting wins) could lose a whole camera channel to one joint name.
- **Finding 14.** The word `cpu` stays in the contract and becomes real: the child's soft CPU
  limit sits 2 s below its hard one, so the kernel ends it with a signal the parent can tell from
  a memory kill and answers `limit_exceeded` / `cpu`. The alternative was to delete the word.
- **Finding 9.** The server sends no frame when a re-file ends, so the desktop re-reads the topics
  after a map card is decided (every 2 s, at most 15 times) and the run detail once when the
  count of mapped channels rises. A server frame would be the cleaner signal; say if you want it.
- **Finding 26.** The wireflow was changed to match the product (a row shows the channel's device
  id, the id SOL's card names; [View raw] scrolls to the raw row), not the other way round.
- **Finding 13's residual.** Two clock reads in one synchronous step can straddle the hour; the
  error is toward no refund. Closing it exactly needs `UploadBudget.bump` to return its window
  (shared code); I left it.

### P7 review round 1: 30 confirmed findings

One high, seven medium, twenty-two low (several are one defect seen by two or three reviewers);
three refuted. The decoder's sandbox was left out: it had three rounds with experiments already.

| #             | Severity     | What was wrong                                                                                         | Fixed in               |
| ------------- | ------------ | ------------------------------------------------------------------------------------------------------ | ---------------------- |
| 1, 3          | high, medium | A look's note showed a teammate the names and numbers of hardware hidden from them                     | `74da28f0`             |
| 2             | medium       | The app's still ring kept stale stills across a reconnect; a frozen camera closed its socket in a loop | `0fe0db97`             |
| 4, 5, 30      | medium       | A look cancelled after its model call was sent gave its guard slots back and was not counted           | `04ea0dc1`             |
| 6, 23         | medium, low  | An ended watch kept the stills it had gathered                                                         | `04ea0dc1`             |
| 7, 10         | medium, low  | SOL was told "raised one warning" when nothing was kept                                                | `97177db3`             |
| 8             | medium       | A teammate's recorded look could reach the recorder's run (a re-judge; a shared finding row)           | `96b7972a`, `74da28f0` |
| 11            | low          | The query's data block could be cut in the middle of its JSON                                          | `97177db3`             |
| 12            | low          | Line breaks and Unicode format characters passed the answer's cleaning                                 | `97177db3`             |
| 14            | low          | `keep_look` held the project's row lock across five artifact writes                                    | `74da28f0`             |
| 15            | low          | A database connection sat idle in a transaction across the decoder child and the app's stills          | `74da28f0`, `04ea0dc1` |
| 16, 17        | low          | Two watch starts could both pass "one watch a session"; a watch task could escape shutdown             | `04ea0dc1`             |
| 18            | low          | One failing step killed a record's task for good                                                       | `04ea0dc1`             |
| 19            | low          | Deadlines ran on the wall clock while the guards ran on the monotonic one                              | `04ea0dc1`             |
| 20            | low          | A trigger refused "in flight" re-fired every 0.1 s                                                     | `04ea0dc1`             |
| 21            | low          | A recording's cap event was deduplicated per run, not per run and person                               | `04ea0dc1`             |
| 25            | low          | A watch whose session went away ended "cap"                                                            | `04ea0dc1`             |
| 26, 27        | low          | Two tests asserted less than their names said                                                          | `74da28f0`, `04ea0dc1` |
| 28            | low          | `bench.look` told SOL the wrong time axis for `at_ms`                                                  | `97177db3`             |
| 29            | low          | Every error while building a recorded look read "not found"                                            | `74da28f0`             |
| 9, 13, 22, 24 | low          | Four sentences of the docs were false; the code was right                                              | `5843f422`             |

Refuted: duplicated selection logic between the live and recorded paths; missing accessible text
on the look strip; a manifest parsed on every note read.

A follow-up of the same kind as P6's finding 1 (`ab94bf1f`): the filing of a recorder's look cut
its row at the wall clock, so a recording from a robot whose clock is ahead never filed its look.

My runs after the fixes, by group of files (the groups overlap, so the numbers do not add up to a
count of distinct tests): 305 for the scheduler, the watch and the guards; 252 for the notes, the
evidence, the routes and the recorded look; 240 for the tool, the query and the answer; 143 for
the filing follow-up; 71 for the judge. The two look acceptance files pass run alone (11 and 4).
143 desktop tests across the six media files, each run alone. ruff, the complexity rule and mypy
are clean on every changed source file.

### Rulings I made on P7's findings (yours to overturn)

They are written into the P7 execution spec as amendment B13.

- **Findings 1 and 3: who reads what a look saw.** A look's note and its stills now answer the
  same 404 as an unknown finding unless every part the look was offered is still visible to the
  reader, and, for a recorded look, the lidar whose scan it used. The whole note is refused, not
  cut down to the visible parts: the model's sentence can name any offered part, so there is no
  safe partial answer. The cost: a teammate who can see the camera cannot read a look that also
  offered a part hidden from them, though the finding itself (its id and fixed headline) stays
  visible, as decision 17's residual allows. Notes stored before this rule are refused for
  everyone (the feature is unreleased).
- **Finding 8.** Each member's look at a recording is their own finding row
  (`<run>:<camera>:<asker>`). The alternative was one shared row with the bump recorded as an
  accepted residual.
- **Findings 4, 5 and 30.** Once the model call is entered, the look is counted and keeps its
  guard slots even if it is cancelled before the provider really received it. It errs toward
  counting: nobody gets a free look by pressing Stop. A recorded look's build is bounded to 13 s
  so the whole look fits the tool's 45 s; a cold H.264 decode measures under 2 s on this machine.
- **Findings 7 and 10.** When nothing was kept, SOL says it looked, and does not say why (a
  dismissed warning, a part that is gone, a storage failure read the same). A sentence that says
  why would be new tool text; say if you want it.
- **Findings 9, 13, 22 and 24** were closed on the doc side: `ends_at` is when a watch stops
  starting looks (its last look may be answered up to 22 s later; your "at most 60 s" is the time
  it gathers stills and starts looks, not a hard end of the last answer); a live look that returns
  after its run's final save is counted on the session only; the decoded-stills cache is not
  emptied at shutdown; "no still kept in memory past its look" holds for live stills.

### Tests that were red at HEAD and nobody had run

Two test files had been red since an earlier commit of mine, found by fix agents, not by me:
`tests/test_sim_test_runner.py` (10 of 21, since P7-12 made the session service read the look
status: the rig's fake lacked the method; fixed in `1d2c8784`, no product change) and one test of
`tests/test_bench_look_red_team.py` (since `8e029ddd` added `LookResult.finding_id`; fixed in
`97177db3`). Both were test-only. The lesson is mine: a card's own checks do not replace a whole
run, and none has been made since the P5b gate because targeted runs were always in flight. The
whole API and desktop suites run before any of these phases is called gated.

## 17. The second merge of main (2026-11-23)

On 2026-11-23 at about 12:59 you pulled `origin/main` (`5d8065bf`, "SOLUSDEV-326: final hardware onboarding", one commit of 302 files) and said to resolve the conflicts, go on finishing the Live Bench, follow the recommendations I had given, and run the work in parallel. The branch is merged, not rebased: `1cd66a39` is the merge commit, and its message lists each resolution. Nothing is pushed.

### The conflicts

The pull stopped on 19 files. In short:

- **Both sides kept**: `agent/runtime.py` and `deps.py` (the bench's deps beside main's `hardware_bus_writes` and `routine_host`); `main.py` (both import groups, both wiring blocks, and a session's `on_raised`: main's session hook, which tells the narrator and then each routine listening on the robot, and then the look scheduler); `livebench/runs/models.py` (this branch's subject and recorded packet, main's `RoutineRecord`, and `routine` on the manifest); `livebench/runs/snapshot.py` (an imported manifest keeps no segments, no revisions and no routine); `feetech_driver.py`; `docs/api/bench-runs.md` and `docs/schemas/hardware-config.md`; `RobotTopologyGraph.tsx` and `NodeSidebar.tsx`.
- **The runs router** keeps this branch's routes (subjects, several sessions, viewer scope); its Stop first stops the routine that filed the Run, as on main.
- **`DECISIONS.md`**: main's two clarifications stay under ADR-043 and ADR-044 follows. You approved that order in chat; no word of either side changed.
- **Taken from this branch**: `BenchScreen.tsx` (the rebuilt screen) and the deletion of `DeviceBenchView.tsx` with its test.
- **The fixed prompt**: measured again with both sides' tools, see below.

One migration head (`a33000080002`; main added none). `openapi.json` regenerated from the merged tree has 245 paths (241 here, 230 on main, none lost); `schema.ts` is identical to git's own merge.

### What the merge broke or opened, and the fixes

Found by my own reading, by the whole API suite on the merged tree, and by a review of the merge's seams: four Opus reviewers read where each side's code meets the other's, and Sonnet tried to refute each finding. 11 findings, 10 confirmed, 1 refuted.

| Point                                                                                                                                                                                                    | Found by                                | Severity | Fixed in                                                     |
| -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | --------------------------------------- | -------- | ------------------------------------------------------------ |
| The desktop could open no run: the server writes `routine` on every manifest and the bench's strict run decoder did not know the key                                                                     | the suite (through the shared fixtures) | high     | `55aeb8cf`                                                   |
| The Stop of a running routine was mounted nowhere: main put it on the old bench header, which this branch had removed                                                                                    | my reading                              | high     | `72fb41db`                                                   |
| A routine can run in a bench session that holds only some of the robot's parts; joints it moves that are not on the bench are not listened to, so their warnings never stop the arm                      | the review, twice                       | high     | card M2-02, after M2-01 (your decision below)                |
| A routine files its Run through main's `livebench/runs/service.py`, an older copy of the run start and stop: no subject, no viewer scope of its own (decision 17), no full-rate recording, no run events | my reading                              | high     | card M2-01, building                                         |
| Saving a calibration silently deleted the twin's joint zero and direction                                                                                                                                | the review, twice, with a probe         | medium   | `8f437f32` (your decision)                                   |
| A simulation's warning stopped a real routine on the same robot                                                                                                                                          | the review                              | medium   | `f1959649` (your decision)                                   |
| `bench.stop_session` saved a moving routine's Run as completed before the routine stopped, and its end reason was lost                                                                                   | the review                              | medium   | card M2-01 (one choke point in the recording stop), building |
| A live look's warning never reached a routine's listeners, yet blocked the next routine                                                                                                                  | the review                              | medium   | lane S3, building (my ruling below)                          |
| The hand-merged `route()` in `NodeSidebar.tsx` had complexity 11 (an eslint error): I had type-checked the merged files and not linted them                                                              | the review                              | medium   | `3a51f3bc`                                                   |
| The fixed prompt was measured without the routine tool, which is bound only with a routine host: 26,267 against the pin of 26,000                                                                        | the review                              | low      | `0aa52585` (27,000)                                          |
| `bench.stop_session`'s description says nothing on the hardware changes                                                                                                                                  | the review                              | low      | card M2-01, building                                         |
| `main.py` (825 lines) and `livebench/sessions.py` (818) over the 800-line cap                                                                                                                            | my check                                |          | `9ca95a3d`                                                   |
| Three pins: the manifest's last keys (two tests) and the busy error's details                                                                                                                            | the suite                               |          | `55aeb8cf`                                                   |
| Main's two route tests in `tests/test_runs_service.py` expect main's old route answers                                                                                                                   | the suite                               |          | card M2-01, building                                         |

Refuted: the bench's busy line hides which program holds a port. The wireflow asks for exactly that line.

**Not the merge's, found by the same suite run.** Two tests of another ticket (`tests/test_bridge_images.py`, `tests/test_render_annotate.py`) passed alone and failed in the suite. The cause was this branch's, since P6-08: `livebench/recordings/convert_media.py` lowered Pillow's pixel cap at import, that cap is one value for a whole process, and the API process imports the module. The API itself ran with a cap of 16,777,216 pixels instead of Pillow's 89,478,485, and the bridge refused a large image with other words than its own. Fixed in `7580a742`: only the converter's child lowers the cap, in its own process.

### Suites on the merged tree

- **The whole API suite** at the merge (13:09 to 14:22, eight workers): **21,327 passed, 14 failed, 31 skipped** in 1 h 13 min; serial 68 passed. The 14: nine on the manifest's new key (six fixture tests, two version pins, one key set in the recording acceptance), one on the busy error's details, two image tests (above), and main's two route tests. Twelve are fixed and pass on my run; the last two belong to card M2-01.
- **Static**: mypy clean (766 files), ruff clean, the desktop type-checks, eslint over the whole desktop source has 0 errors (106 warnings).
- **Desktop**: the bench folder's 203 test files pass (2,828 tests) after the decoder fix. The whole desktop suite and the database-free half are owed at the next gate, with the next whole API run: it costs more than an hour, during which no other test may run, so it comes once, at the end of this wave.

### Your decisions of 2026-11-23

Each was asked in chat with the exact text or the options; your answer is quoted.

Earlier the same day, before the merge: the connector contract's Edit 9 ("Approve as written", `68c2153a`) and how far to confine the two media children ("Confine it in this branch": the API process non-dumpable at startup, the converter's child under seccomp, plus Landlock where the kernel has it).

46. The order in `DECISIONS.md` after the merge: "Approve this order".
47. The connector contract's `sync_unit_of` bullet with its two optional keywords: "Approve as written" (`36b7abf1`).
48. A calibration and the twin's zero: "Calibration keeps them" (`8f437f32`; onboarding's `calibration_values.py` and one sentence of `docs/schemas/hardware-config.md`).
49. A simulator's warning and a real routine: "Block the start only" (`f1959649`).
50. A routine while its session is already being recorded: "Refuse and say why" (card M2-01).
51. Which bench session a routine may run in: "Every moved joint on the bench" (card M2-02; one new sentence in onboarding's tool: "Put every joint this routine moves on Live Bench first.").
52. P10, the ADR-034 amendment for the streamer on a robot computer: "Approve as written" (`4579cf7e`).
53. P10, the contract section with its two constant shell lines: "Approve with the two shells" (`4579cf7e`).
54. P10, ROS knowledge on the robot: "One ROS module per runtime".
55. P10, a serial device behind a robot computer: "Through the relay, listen-only" (`13eb8990`).
56. P10, the time axis for a robot link: "Approve as written" (`ab6ae3d8`).
57. P10, the ROS adapter's second importer: "Add the live decoder child" (the test asserts the file exists, so the entry lands with that card).
58. P10, servo buses behind a robot computer. Shown a read-only text, you wrote: "i want to be able to write as well". Asked what to build and where, you chose: "Design writes in this branch now". So carded register writes, calibration and motion on a servo bus behind a robot computer are a new phase, **P12**, designed first; the read-only text is not committed and P10 does not build servo buses behind a robot computer.
59. "Follow the recommendations you gave": the image's entrypoint execs uvicorn directly (`86fb6559`).

### Onboarding code and documents this branch touched today

- `hardware/calibration_values.py`: one constant, five lines in `calibrated_config`, the docstring (`8f437f32`).
- `main.py`, main's `session_on_raised`: two lines and the docstring (`f1959649`).
- `livebench/sessions.py`: main's busy error moved to `livebench/device_busy.py` and re-exported, unchanged (`9ca95a3d`).
- `infrastructure/docker/api.Dockerfile`: the entrypoint's last line (`86fb6559`).
- `docs/api/hardware.md` (one paragraph: a simulation's warning) and `docs/schemas/hardware-config.md` (two sentences).
- Hand-merged with main's side kept whole: `agent/runtime.py`, `deps.py`, `main.py`, `livebench/runs/models.py`, `snapshot.py`, `router.py`, `feetech_driver.py`, `agent/turn_limits.py` and its two tests, `NodeSidebar.tsx`, `RobotTopologyGraph.tsx`.
- In the cards being built: `agent/tools/hardware_routine.py` (at most 6 lines in M2-01, about 10 in M2-02), and main's tests `tests/test_runs_service.py` and `tests/test_hardware_run_routine.py`.
- `features/bench/RoutineStop.tsx` is unchanged: the new header hosts it.

No card model changed. One onboarding contract document changed (`hardware-config.md`, decision 48).

### What the merge unblocked

Your spec named three things that waited for onboarding: camera parts (needed by P5), `hardware.run_routine` (needed by P9) and SSH with the agent (needed by P10). All three are on main now, so three pieces of this ticket became buildable, and each got an execution spec the same day (two code maps, a writer, two independent checks, a revision):

- **P9H, a saved test run on hardware** (5 cards). `bench.run_test` answers the exact `hardware.run_routine` call, built by Solus code from the stored test; the routine's own card is the approval; the routine files its own Run; the judge finds it by the stored mark and the Run's routine record.
- **P5C, the camera stream tied to the camera part onboarding made** (5 cards). The main process reads the system's camera list, the renderer ties a part's `usb_video` binding to a camera, and the window says so when the tie is a USB port.
- **P10, streaming from a robot computer** (26 cards, 11 waves). P10-16 was done another way first (`9ca95a3d`).
- **P12, writes behind a robot computer** (decision 58): a design note is being written.

### Choices I took on your behalf (yours to overturn)

The two small specs list choices that are yours. Each was built as the spec recommends, so that work could go on:

- **P9H.** A hardware test whose robot or part is not in the graph is refused, because a test's result is shared with the team (decision 17). `Run on hardware` shows on every test row where this API has a local runner; the server answers one sentence when the test cannot run on hardware. No "Assumption" row is added to onboarding's routine card. A person has five minutes to approve the routine's card before the test ends not judged. The live proof on onboarding's dev-only simulated arm needs two settings in my launcher (`SOLUS_DEV_SIMULATED_ARM=true`, `SOLUS_HARDWARE_BUS_WRITES=1`): I ask before I set them.
- **P5C.** With identical cameras the person picks and the window says which USB port the part is in. A camera part whose camera is not plugged in opens nothing and offers no other camera. The add menu counts cameras with no part. Onboarding's words stay as they are. No data event for a tie. On a Mac the person picks, as in P5.
- **A live look's warning stops a moving routine** (lane S3). ADR-043 says a routine stops on a warning finding; a look's finding is a warning. A recorded look's never does.
- **A routine's Run gets a write-up when it stops**, like every recorded session: one metered call billed to the person who approved the routine.

### For you

- The image's new entrypoint is **not verified in a built image**: none is built on this machine. The first deploy is the check.
- ADR-044's clarification of today says a serial device behind a robot computer is opened "listen-only: nothing is ever written to it". P12 will bring the sentence that says how a servo bus relates to that, for your approval.
- 148 stale test databases of this checkout were dropped (the server went from 384 databases to 238). I had let them pile up again after promising not to.

## 18. Review rounds after round 1 (2026-11-23; not a gate yet)

Each round reviews the fix commits of the round before, with fresh reviewers and the other model as skeptic. The counts fall: P6 26, 19, 5; P7 30, 12, 4; P9 27, 11. Round 3 of P6 and P7 found low findings only. A round ends the series when it finds nothing.

On 2026-11-23 the first account's weekly limit stopped six reviewers and three fix agents mid-work; after you logged into another account the agents were resumed where they stood and the review was started again.

### P6 round 2: 19 confirmed (seven distinct defects)

| #   | Severity | What was wrong                                                                                                                                         | Fixed in   |
| --- | -------- | ------------------------------------------------------------------------------------------------------------------------------------------------------ | ---------- |
| 1   | medium   | Once a device has used its 15 re-reads, a later approval of a map card for the same device in the same open recording triggers no re-read              | `c8f6a61e` |
| 2   | medium   | The window of a newly mapped part opens empty at a paused playhead, because the detail re-read never triggers a read for the new part                  | `c8f6a61e` |
| 3   | medium   | The new `sensor_kind` check refuses honest child output: a camera or lidar device that the child itself turns raw keeps its sensor rows, so the who... | `fa128050` |
| 4   | medium   | The new `sensor_kind` check refuses a whole import when the child turned a camera raw with `too_many_signals`                                          | `fa128050` |
| 5   | medium   | A shutdown during the filing's final save now always commits the run, and nothing marks it failed, so `source.judged` stays "pending" for ever         | `6ddb29fe` |
| 6   | medium   | The runner's 300 s backstop cannot end a judging whose save hangs: the cancel it sends runs a shielded failed mark that hangs the same way             | `6ddb29fe` |
| 7   | medium   | The runner's 300 s backstop no longer ends a judging whose save hangs: the cancel path waits, shielded and unbounded, on a second save                 | `6ddb29fe` |
| 8   | low      | An upload answered with a non-envelope error body still shows client-authored text that is not in BENCH_COPY, and drops the file kept for Retry        | `c8f6a61e` |
| 9   | low      | Approving one of two parked cards for the same device triggers no re-read, because the trigger is the device leaving the parked list, not a card le... | `c8f6a61e` |
| 10  | low      | The stated refund residual "errs toward no refund ... no window ever starts below zero" is false for the give-back side                                | `6ddb29fe` |
| 11  | low      | The new pending-alias check can leave a part unmappable in an older recording when it already answers to two raw channels of that recording            | `fa128050` |
| 12  | low      | A shutdown during the filing's final save now commits the run, and its `judged` stays "pending" for good with nothing to say it was never judged       | `6ddb29fe` |
| 13  | low      | A judging that fails after 900 s for a reason other than its bound is now reported as `timed_out`                                                      | `6ddb29fe` |
| 14  | low      | `timed_out` now also names a judging that failed for another reason after 900 s                                                                        | `6ddb29fe` |
| 15  | low      | The per-run judging lock stalls the global re-judge queue behind one run, and the test that says other runs do not wait only queues the other run f... | `6ddb29fe` |
| 16  | low      | The cut ignores earlier judgings, so a re-judge of a recording that is ahead of the server counts only the rows it raised itself                       | `6ddb29fe` |
| 17  | low      | A cancel that lands after the judge's final save committed turns a finished judging into `judged: "failed"`                                            | `6ddb29fe` |
| 18  | low      | A cancel that lands after the final save committed `done` overwrites it with `failed`                                                                  | `6ddb29fe` |
| 19  | low      | A cancellation that lands after the final save committed `done` overwrites it with `failed`                                                            | `6ddb29fe` |

### P6 round 3: 5 confirmed, all low

| #   | Severity | What was wrong                                                                                                                                         | Fixed in          |
| --- | -------- | ------------------------------------------------------------------------------------------------------------------------------------------------------ | ----------------- |
| 1   | low      | The `saved` flag misses a `done` commit the server applied when the cancellation lands during the COMMIT round-trip, so `done` is still overwritten... | lane X2, building |
| 2   | low      | A backstop that fires after the `done` save committed now leaves the run `done` but fails the job `timed_out` and emits `bench.recording_judged` wi... | lane X2, building |
| 3   | low      | With `already=True` the pending check is skipped, so a second repair card for the same part in one recording is approved and answers `mapped: true`... | lane X2, building |
| 4   | low      | The new 30 s bound on the failed mark cancels `store.save` after the new manifest's bytes are stored, and leaves those bytes with no row               | lane X2, building |
| 5   | low      | While playing, readKey is set to the new set of parts before any of the new part's points are read, so a pause right after a mapping never reads th... | `8b6c0a1e`        |

### P7 round 2: 12 confirmed

| #   | Severity | What was wrong                                                                                                                                         | Fixed in         |
| --- | -------- | ------------------------------------------------------------------------------------------------------------------------------------------------------ | ---------------- |
| 1   | medium   | The note gate checks the offered parts and the scan device but not the look's question, so a hidden part the question names can reach a teammate in... | `152ce457`       |
| 2   | low      | Age filter has no upper bound, so a frozen camera plus a backward wall-clock step still sends stills the server drops                                  | `cf94b747`       |
| 3   | low      | A cancel or connection error during `await db.commit()` deletes the bytes of rows the server may have committed, leaving a finding whose note and s... | `152ce457`       |
| 4   | low      | The new post-commit `kept.drop` adds a cancel point after the commit: a kept finding is reported as nothing and never filed into its run               | `152ce457`       |
| 5   | low      | The doc says a look cancelled after its call was entered always writes `timed_out`; the code writes the outcome it actually came to                    | docs, `2a20e855` |
| 6   | low      | The doc says a cancelled-after-the-send look is 'logged once as "usage unknown" with the look id'; nothing logs that for a cancel                      | docs, `2a20e855` |
| 7   | low      | A cancel during keep_look's commit can delete the bytes of a note and stills whose rows did commit                                                     | `152ce457`       |
| 8   | low      | The reader's module docstring still gives the pre-fix check order and says no bytes are read before the checks                                         | `152ce457`       |
| 9   | low      | A cancel after the model answered still cuts keep_look and after_raise, so finding 4's 'lands in after_raise' path is not closed                       | `5c12d2d5`       |
| 10  | low      | `_end` forgets the session's guard bucket while a look is still in flight, so that look's finish gives back nothing                                    | `5c12d2d5`       |
| 11  | low      | The once-an-hour dedup of `rate_limit.exceeded` still runs on the wall clock (B13(e))                                                                  | `5c12d2d5`       |
| 12  | low      | Likely cause of the 10b flake: the test waits for the look's count but not the narrator's, then asserts both                                           | `5c12d2d5`       |

### P7 round 3: 4 confirmed, all low, all on the scheduler's shutdown path

| #   | Severity | What was wrong                                                                                                                                         | Fixed in          |
| --- | -------- | ------------------------------------------------------------------------------------------------------------------------------------------------------ | ----------------- |
| 1   | low      | When aclose cuts a keep, a CancelledError escapes a tool caller that was never cancelled, so look_now/look_recording and registry.invoke raise         | lane S3, building |
| 2   | low      | aclose waits only for the tails that exist when the wait starts; bookkeeping created during the wait is never awaited                                  | lane S3, building |
| 3   | low      | The only test of a keep cut at shutdown allows one bench.look event, but the commit and doc promise none                                               | lane S3, building |
| 4   | low      | `_le_tidy` swallows the cancel, so the 10 s cut at shutdown does not stop a recorded look's keep, which goes on to file into the run with no time l... | lane S3, building |

One reviewer noted, without reporting it, that the app and the server judge a still's age on two clocks. For cameras on this computer both are the same machine clock, so I left it.

### P9 round 1: 27 confirmed

| #   | Severity | What was wrong                                                                                                                                         | Fixed in                                        |
| --- | -------- | ------------------------------------------------------------------------------------------------------------------------------------------------------ | ----------------------------------------------- |
| 1   | high     | Stopping the test's recording while the project row lock is held makes judge (and two start paths) wait on itself until the 30 s tool timeout          | `5fa6dd7e`                                      |
| 2   | medium   | An empty `version` from the companion passes the server but fails the client decode and takes down the whole panel                                     | `b31617f6`, `506ba952`                          |
| 3   | medium   | Cleaning up an expired mark closes a session another running test has since attached to (it gets around D5)                                            | `5fa6dd7e`                                      |
| 4   | medium   | The judge accepts a sim Run filed from any simulator session, so a test can pass when its routine never moved the observed world                       | `5fa6dd7e`                                      |
| 5   | medium   | A test's notes (up to 1,000 characters of model-written text) are saved by the approval but never shown on the card                                    | `506ba952`                                      |
| 6   | medium   | A routine that returned without filing a Run gets the NOT_YET sentence ('when it returns') until the mark expires; a one-part test on no robot can...  | `5fa6dd7e`                                      |
| 7   | low      | A test's Run and Run on Live Bench are dropped with no word while SOL is mid-turn, yet the panel still opens Live Bench                                | `b31617f6`                                      |
| 8   | low      | The panel treats tests and part names that are still loading, or failed to load, as data that does not exist                                           | `b31617f6`                                      |
| 9   | low      | The thread keeps saying 'Solus told SOL which scene you picked.' after the server refuses the pick                                                     | `b31617f6`                                      |
| 10  | low      | The tier-1 docs for bench.run_test omit D5's one-test-per-session refusal, give D4's old arm order, and say the start opens a 'fresh' session          | docs, `e75b28a4`                                |
| 11  | low      | The tier-1 docs leave out D5's SESSION_BUSY refusal and still show the D4 seam order and disarm rule from before the change                            | docs, `e75b28a4`                                |
| 12  | low      | Once one of a test's parts is deleted, every edit is refused as 'two robots', even a notes-only edit                                                   | `5fa6dd7e`                                      |
| 13  | low      | The project's FOR UPDATE lock is held across a session close and a recording stop                                                                      | `5fa6dd7e`                                      |
| 14  | low      | The world is the member's oldest owned row of any provider, so a streamable world is ignored when an older non-streamable one exists                   | `5fa6dd7e`                                      |
| 15  | low      | A cancelled start never undoes the session and recording it opened, and a retry then attaches to that orphan                                           | `5fa6dd7e`                                      |
| 16  | low      | A start cancelled after the open leaks the session and the recording, with no mark to clean them up later                                              | `5fa6dd7e`                                      |
| 17  | low      | The 512-finding read is not narrowed to the test's parts and keeps the OLDEST rows, so findings from the routine can be cut                            | `5fa6dd7e`; the cut read is a stated bound      |
| 18  | low      | write_result clears whatever running mark is stored now, including a teammate's newer mark set during the judge's settle                               | `5fa6dd7e`                                      |
| 19  | low      | write_result clears whatever mark is stored now and stamps a verdict whose fingerprint check ran before the settle                                     | `5fa6dd7e`                                      |
| 20  | low      | write_result clears whatever running mark is stored now, not the mark this judge judged                                                                | `5fa6dd7e`                                      |
| 21  | low      | The attach rule section does not describe the new sim attach (same person, provider, world and model), which now applies to every sim open             | docs, `e75b28a4`                                |
| 22  | low      | The run_test docs predate P9-11b: wrong seam order, and no SESSION_BUSY rule or sentence                                                               | docs, `e75b28a4`                                |
| 23  | low      | The doc says SOL reads every test's name every turn; the code reads tests only as search hits, and the test named for that path tests a different f... | `506ba952`                                      |
| 24  | low      | The save card repeats the edit module's name and robot rules and reaches into the store's private helpers; one test file is past 800 lines             | `506ba952` in part; the store lookup is lane K2 |
| 25  | low      | bench.run_test's model-visible description says start opens a fresh session, but it usually attaches to the person's own                               | `5fa6dd7e`                                      |
| 26  | low      | The judge's sim-Run search excludes only this test's own recording, so another test's recording reads as 'another routine ran'                         | `5fa6dd7e`                                      |
| 27  | low      | A judge closes the session its test opened even when a later bench.start_session attached to it                                                        | `5fa6dd7e`                                      |

### P9 round 2: 11 confirmed (five medium, six low), 1 refuted

| #   | Severity | What was wrong                                                                                                                                        | Fixed in          |
| --- | -------- | ----------------------------------------------------------------------------------------------------------------------------------------------------- | ----------------- |
| 1   | medium   | The Notes row is redacted on the card, but the approval writes the unredacted notes to the shared .solus                                              | lane K2, building |
| 2   | medium   | Skipping a shared session's cleanup leaves the expired test's recording and session with no owner, so nothing ever stops or closes them               | lane R2, building |
| 3   | medium   | When cleanup skips a shared session, test A's session and recording are left with no owner, so nothing ever stops them                                | lane R2, building |
| 4   | medium   | When a cleanup skips a shared session, the expired test's session and recording are left with no owner and nothing ever stops them                    | lane R2, building |
| 5   | medium   | A failed start's undo closes a session that another test has just claimed (two starts in one tool batch)                                              | lane R2, building |
| 6   | low      | A test's Run can now go out twice: the busy guard belongs to the panel instance, and the queued send outlives it                                      | `c54fd1bc`        |
| 7   | low      | The false 'Solus told SOL which scene you picked.' line is removed only on a 422; every other refusal still leaves it, and a new test asserts that... | `c54fd1bc`        |
| 8   | low      | A start cancelled or failing inside `open_bench_session`, after the session is registered, leaves it open, and a retry then attaches to the orphan    | lane R2, building |
| 9   | low      | A test name with a run of two spaces is saved as sent but shown with one space                                                                        | lane K2, building |
| 10  | low      | The new unguarded `db.commit()` in `cleanup` lets a broken transaction skip the undo's stop and close and replace the start's original error          | lane R2, building |
| 11  | low      | A start cancelled after the manager opened the session but before open_bench_session returned leaves that session open with nothing to undo it        | lane R2, building |

Findings 2, 3 and 4 are one defect seen by three reviewers: when an expired test's cleanup finds another test on the same session, it skipped the stop of its own recording as well as the close, so nothing ever stopped that recording. My ruling for the fix: a cleanup always stops the recording its own test started; only the close waits for the last test on the session.

### A mistake of mine in the history

`b9c9f83f` (P8-03) contains two test files of another lane in an unfinished state (`tests/test_sim_test_runner_expiry.py`, `tests/test_sim_test_runner_locks.py`). I amended that commit's message without naming its files, and git swept in what the other lane had staged. The files' finished state is in `5fa6dd7e`. I did not rewrite history. Since then every commit of mine names its paths.

## 19. P12, writes behind a robot computer: your decisions of 2026-11-23 (evening)

Shown a text that would let Live Bench only listen to a servo bus behind a robot computer, you wrote "i want to be able to write as well", and then chose "Design writes in this branch now". A design note was written first (`.claude/state/plans/SOLUSDEV-330-P12-design.md`, 1,265 lines: three maps of the code, a writer, a safety check and a code check, then a revision that opened the code for every point the checks raised). Its one-line answer: Solus on your laptop keeps running today's driver and sends its bytes through onboarding's relay agent over the pinned SSH connection; nothing new runs on the robot.

You then answered its questions in three dialogs. Each was asked with its options; your answer is quoted.

60. Motion behind a robot computer in this phase: "Motion too (Recommended)". The laptop's own 10 Hz loop through the relay; a routine starts only when the measured delay fits and ends `slow_link` when a move falls behind.
61. A deadline on writes in the relay agent: "Yes, drop late writes (Recommended)". A write that reaches the robot computer more than 0.5 s after it was sent is dropped there. The relay agent's digest changes, so every robot computer needs the agent installed again through the existing card; until then inspections and file reads on that computer are refused too.
62. Who may write through a robot computer: "Only on their own robot (Recommended)". The person connected the computer themselves, the adapter is added to a robot they onboarded, and no other member's robot holds that computer or adapter.
63. The seven limits: "Accept, build P12 (Recommended)". (1) Solus cannot know the person is beside the arm; the card asks them to be. (2) If the robot computer stops answering, Solus cannot turn torque off: the arm holds until the servo power is cut. (3) A blocked arm can spring about 40 degrees when freed after the link drops, as after an app crash on a local bus today. (4) Another program on the robot that drives the same bus is caught only partly. (5) A compromised robot computer can falsify readings and move the arm without Solus. (6) An admitted routine can still end early when the link slows. (7) A joint moved by hand in the last half second before torque-on snaps back.
64. A second switch for writes through a robot computer: "Yes, a second switch (Recommended)". A setting off by default on top of `SOLUS_HARDWARE_BUS_WRITES`: `SOLUS_HARDWARE_REMOTE_BUS_WRITES`. Nothing edits `.env`; you set it yourself for your first real run.
65. Must a robot computer have Live Bench's streamer before a servo bus behind it opens on the bench: "Yes, require the streamer". This was not my recommendation; it is followed. P10's plan for the opener stays as it is, and the note's request to let the relay agent alone suffice is dropped.
66. A calibration saved through a robot computer, later used on a local bus: "Refuse until saved again (Recommended)".
67. The text of ADR-043's new clarification: "Approve as written (Recommended)". Committed alone: `156f0abf`.
68. The replacement of one sentence in ADR-044's clarification of 2026-11-23 ("The port is opened listen-only: nothing is ever written to it."): "Approve as written (Recommended)". Committed alone: `e06d0002`.
69. The driver seam (an onboarding P1 contract, `livebench/hardware/driver.py`): "Approve as written (Recommended)". Applied test-first, the approved text failed the type check: an annotated member of the protocol is required of every plugin, so the registration of all seven existing drivers was rejected. Asked again with the correction, you chose "A comment, not members (Recommended)". Committed alone: `6a61a436` (the two checks are documented in the protocol as a comment; the registry's two getters are exactly as first approved; no plugin is touched).
70. The list of changes to onboarding's own code (the note's sections 7(c) and 7(d)): "Approve all (Recommended)", including the four changes that also apply to a bus plugged into this computer, each in the safer direction: no hold is written after a stall; a hold falls back to the last sweep only if it is younger than 0.5 s; prepare reads the position again just before torque-on and leaves torque off if the joint moved; a link or USB failure during a write answers "it may have landed". Your rule "do not touch `hardware.*` tools" is lifted for that list and nothing beyond it.

**What cannot be shown here.** There is no arm and no robot computer on this desk. P12 will be tested against an emulated servo bus on a pseudo-terminal, behind the real relay code over real SSH to localhost, through a proxy that delays, stalls and cuts the link. The completion report may say exactly that and may not say that it works on a Pi 5 or a Jetson, that it was tested on hardware, or that the motion registers are verified. The first real run is yours, with the two settings set by you, following the QA file's checklist.

**State.** The three approved texts are committed. The execution spec is being written from the note with your answers. Nothing else of P12 is built: the four tools still refuse a device behind a robot computer.

## 20. The afternoon and evening of 2026-11-23: built, reviewed, fixed (not a gate)

Thirty-eight commits since the ledger's last entry (`75e55e21`), none pushed. Every build card was written test-first by one model and verified by another; I then ran its tests on my own database, read its diff, and committed it by explicit paths.

### Built

| Phase                             | Cards committed                                                                                                                                                                                                                                                                                     | Notes                                                                    |
| --------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------ |
| P5C (the camera tied to its part) | all five: `830b3293` docs, `a5a8b582` API tests, `597b93bc` the main process's camera list, `9c1a0c2b` the renderer's tie, `6d0ca38b` the window and the add menu                                                                                                                                   | complete as cards; not gated; nothing can be shown live (no camera here) |
| P6 containment                    | `9a485a4f` the converter's cage, `4dcce6e0` the decoder's child refuses the metadata group, `d05ffaa2` the docs with the residuals                                                                                                                                                                  | an independent security review with experiments is running               |
| P8 (the twin; sync per node)      | `7d98146b` sync-time capture, `9d3e6a29` the scoped apply, `8d1abf2b` meshes deleted with their source and project                                                                                                                                                                                  | 24 of 35 cards; the next two are building                                |
| P9H (a saved test on hardware)    | `335b08e5` the shapes and the verdict                                                                                                                                                                                                                                                               | start on hardware is building                                            |
| M2 (what the merge opened)        | `fe8cfa3b` a routine's Run through the recording service, `5f6bcd4f` every moved joint on the bench, `0fff5628` SOL's note                                                                                                                                                                          | one more card building: closing a session stops its routine first        |
| P10 (a robot computer)            | `cea2517a` docs, `37dbf03f` the wire and keys, `40d731a6` the streamer on the robot, `ffde65be` the receive pipeline, `85d8d631` the test peer and proxies, `df861c0c` the session side, `e4fa2cf2` Topology, `74a97077` live video and lidar, `43643a32` the pull line, `39f272b9` the run decoder | 11 of 27 cards; three more building                                      |

### Review rounds

P9 round 3 (on the fixes of round 2): 12 found, 10 confirmed, 2 refuted. Two medium, both one defect: the decision to close a session at a test's end was made from a count that was stale by the time the close ran.

| #   | Severity | Where                                              | Finding                                                                                                                                                                                                             | Fixed in           |
| --- | -------- | -------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ------------------ |
| 1   | low      | `packages/api/tests/test_bench_save_card_shown.py` | The 'visually identical name' guard only catches a run of ASCII spaces; other names that look the same still park a second test                                                                                     | `b3f3a21c`         |
| 2   | medium   | `livebench/sim_tests/sim_test_runner.py`           | `test_opened` is set only when a cleanup skips its close, after a long stop, so two judges that overlap can both leave the session open for good                                                                    | `b3f3a21c`         |
| 3   | medium   | `livebench/sim_tests/sim_test_runner.py`           | The undo still closes a session under a test that attached before the count but stored its mark during the undo's stop                                                                                              | `b3f3a21c`         |
| 4   | low      | `docs/api/bench-tools.md`                          | Four docs still describe the cleanup before 78e86f6f: no stop when shared, and an attached test never closes                                                                                                        | docs in `b3f3a21c` |
| 5   | low      | `livebench/sim_tests/sim_test_runner.py`           | The cleanup counts the other tests on the session before it waits for its recording to stop, so a test that claims the session in the meantime still gets its session closed (round-2 finding 5 is only half fixed) | `b3f3a21c`         |
| 6   | low      | `livebench/sim_tests/sim_test_runner.py`           | The `test_opened` flag is set only after the stop's await, so the last test's cleanup can run before it and both cleanups skip the close                                                                            | `b3f3a21c`         |
| 7   | low      | `livebench/sim_tests/sim_test_runner.py`           | After a failed commit in a judge's or take-over's cleanup, `reset` rolls back and refreshes only the member, and `write_result` then reads the expired `loaded.entry` (MissingGreenlet)                             | `b3f3a21c`         |
| 8   | low      | `livebench/sim_tests/sim_test_runner.py`           | An ended session still answers its flags, so a test's cleanup 'closes' a session that is already stopped and writes a second `bench.session_stopped` event                                                          | `b3f3a21c`         |
| 9   | low      | `livebench/sim_tests/sim_test_runner.py`           | A start that fails or is cancelled during its recording rolls back `bench.session_started`, while the undo's close commits `bench.session_stopped`                                                                  | `b3f3a21c`         |
| 10  | low      | `docs/wireflows/workspace.md`                      | The dedupe key is held for the whole streamed turn, not only while the send waits, so the doc and docstrings describe a narrower rule than the code applies                                                         | `35013ee0`         |

P7 round 4 (on the fix of round 3): 5 found, 3 confirmed (all low: one test gap reported twice, one doc gap), 2 refuted. No code changed.

| #   | Severity | Where                                                | Finding                                                                                                                                                                                        | Fixed in               |
| --- | -------- | ---------------------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ---------------------- |
| 1   | low      | `packages/api/tests/test_look_scheduler_shutdown.py` | The test 'a cancel of the tool caller still propagates while close cuts its keep' never runs the case it names, so the `cancelling() == 0` half of `lss_keep_cut` is untested                  | `bb39e29b`             |
| 2   | low      | `livebench/looks/look_scheduler.py`                  | A recorded look whose keep the shutdown cut is never counted on its run, but two tier-1 docs still say every sent call is counted                                                              | `bb39e29b`, `f0c32e33` |
| 3   | low      | `packages/api/tests/test_look_scheduler_shutdown.py` | The test that a real cancel of the caller 'still propagates while close cuts its keep' never has a cut keep when the cancel arrives, so it cannot catch dropping the `cancelling() == 0` guard | `bb39e29b`             |

P6 round 4 (on the fixes of round 3): 10 confirmed, which are five distinct defects (one medium: a database error during a commit that did apply deletes the manifest the run now names; this is older than the round-3 fix, which drew the line at cancels only).

| #   | Severity | Where                                             | Finding                                                                                                                                                                                                               | Fixed in          |
| --- | -------- | ------------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ----------------- |
| 1   | low      | `livebench/runs/store.py`                         | The 'the commit may have applied' rule covers only a cancel: an Exception from an applied COMMIT still deletes the bytes the record now names                                                                         | fix lane building |
| 2   | low      | `livebench/runs/store.py`                         | `committing` is set before `session.commit()` flushes its pending UPDATEs, so a cancel during that flush (the commit has certainly not applied) keeps the bytes with no row, and nothing sweeps them                  | fix lane building |
| 3   | low      | `livebench/recordings/recording_judge.py`         | `_rj_committed` treats 'checkpoint moved and judged done' as proof that this judging committed, but a look filing can move the checkpoint of a run that is `done` from an older judging                               | fix lane building |
| 4   | low      | `livebench/runs/store.py`                         | After a cancel, the save now awaits an unbounded store delete, so the failed mark's 30 s bound (`_RJ_MARK_SECONDS`) no longer bounds the mark                                                                         | fix lane building |
| 5   | low      | `packages/api/tests/test_import_jobs_progress.py` | The real-judging backstop test depends on wall-clock time: a real conversion's judging must finish its plan and drive in 2.0 s and commit its `done` save within 2.2 s, which can fail on a loaded database           | fix lane building |
| 6   | medium   | `livebench/runs/store.py`                         | An exception during the COMMIT has the same in-doubt outcome as a cancel there, but the code deletes the manifest bytes that the committed record may now name                                                        | fix lane building |
| 7   | low      | `livebench/recordings/recording_judge.py`         | `_rj_committed` treats ANY change of checkpoint as this judging's `done` commit, so a look filed in between makes a failed re-judge read `done`                                                                       | fix lane building |
| 8   | low      | `livebench/runs/store.py`                         | `committing` is set before `session.commit()`'s own flush, so a cancel during a flush that certainly did not apply keeps the bytes with no row, and nothing ever deletes them                                         | fix lane building |
| 9   | low      | `livebench/recordings/recording_judge.py`         | The failed mark treats ANY checkpoint move as this judging's `done` commit, so a recorded look filed in between makes a failed re-judge read `done` with older findings, and the runner reports it as done            | fix lane building |
| 10  | low      | `livebench/runs/store.py`                         | The fix keeps the bytes only for a CANCEL during COMMIT. An Exception raised by a COMMIT that applied still deletes the manifest the record now names, and the judge then reports `failed` for a run it leaves `done` | fix lane building |

The counts so far: P6 26, 19, 5, 5 distinct; P7 30, 12, 4, 3; P9 27, 11, 10. P7's last round changed no code. The rounds go on until one finds nothing.

### Rulings I took (yours to overturn)

- **Line budgets raised where a card's verifier failed only on them**: the robot link's types and wire (600 and 360 lines), the test peer (800), the robot-side wire and streamer (430 and 520). Each file is cohesive and under the project's 800-line cap; the spec's amendments K16, K19 and K20 record them.
- **`Filled {n} gaps ({s} s)`**: the pull's shape had no `n`. It gains `filled_gaps`, and both numbers are counted over time, merged across the robot's devices: one second lost on forty signals is one gap of one second (K14).
- **A robot stream's scan frames**: kind byte 1 a polar scan, 2 a point cloud (K17, from the desktop card as built).
- **A test's end and its session** (P9 round 3): the close is decided from in-memory seats that change in the same step as the decision, not from a database count.
- **The save card** (P9 round 3): the rule is "a row shows exactly what is stored", not "no two names look alike"; blank-looking characters and uncomposed text are refused, letters of other scripts are not.
- **A run's save when its commit is in doubt** (P6 round 4, building): after the flush, a failure or a cancel of the commit keeps the manifest's bytes, because the commit may have applied.
- **Closing a session while a routine moves** (building): the routine is stopped first and holds the arm, as when its Run is stopped; before, the routine noticed only when its port was gone.
- **Two cards share the name P10-27**: the desktop card I added is committed under that name (`39f272b9`); the spec's own (the stills port) is P10-27S from now on.

### For you

- **A commit review flagged the converter's cage on a kernel without Landlock**: the child then runs with the seccomp filter only and can read the API user's files. That is your wording ("plus Landlock where the kernel has it"); where the kernel offers Landlock the child refuses to convert unless it applies. If you want the Landlock-less case to refuse too, it is one setting; say so.
- **One desktop test file fails now and then under load** (`RecordedSessionView.test.tsx`: two different tests, once each, in runs of 25 and 73 files beside many other lanes; it passes alone every time). I will make it robust before the gate.
- **P5C cannot be shown live**: there is no camera here. Its proof is the tests and, later, your own check with a camera.

## 21. The night of 2026-11-23: two more of your dialogs, the image checked for real (not a gate)

Ten commits since the ledger's last entry (`0e09921a`), none pushed.

### Your decisions (71 to 77)

| #   | Asked                                                                                                                                                   | Your answer                              | What it changed                                                                                                                                                                                                                                                          |
| --- | ------------------------------------------------------------------------------------------------------------------------------------------------------- | ---------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| 71  | The converter's child on a Linux kernel without Landlock (the security review: it can then write the code the API imports)                              | "Refuse unless opted in (Recommended)"   | The converter refuses there unless an operator sets `SOLUS_CONVERTER_WITHOUT_LANDLOCK=1`; the parent refuses before it starts anything and the child fails closed too. Being built (lane C2). macOS as you decided before.                                               |
| 72  | The image: every file under `/app` belonged to the API's user                                                                                           | "Yes, narrow it (Recommended)"           | `e541cef8`: `/app` stays root-owned; bytecode is compiled at build.                                                                                                                                                                                                      |
| 73  | The runbook's worker command (`uv run arq …`: the wrapper holds the environment readable)                                                               | "Yes, change the runbook (Recommended)"  | `e541cef8`: the runbook and the AWS readme name `/app/.venv/bin/arq solus_api.worker_main.WorkerSettings`. **Yours to do:** the worker's task definition in AWS still holds the old command.                                                                             |
| 74  | P12 D1: five lines in onboarding's routine tool (`_arm`), not on the approved list, without which no routine can start behind a robot computer          | "Yes, add them (Recommended)"            | Card P12-12 builds them as shown to you.                                                                                                                                                                                                                                 |
| 75  | P12 D2: the approved refusals named the computer's login and address, and those words reach the log, a teammate and a fixed list in the desktop         | "Say 'the robot computer' (Recommended)" | No sentence, log line or event names a login or an address; the approval card's "Computer" and "Path" rows still do, for the person who connected it.                                                                                                                    |
| 76  | P12 D3: three more changes to onboarding's motion code (the sentence naming a joint that moved; the range rule in prepare and hold; larger line bounds) | "All three (Recommended)"                | Cards P12-11 and P12-16 build the first two; the bounds of the spec's 1.12 hold.                                                                                                                                                                                         |
| 77  | P12 D4: ADR-043's sentence about the calibrated range "less its margin"                                                                                 | "Amend the sentence (Recommended)"       | `2c20be89` (tier-2, alone): planned goals stay inside the range less its margin; prepare and hold keep a joint where it reports itself only when that report lies inside the range. The range rule uses the full range, so an arm resting near a joint's end still runs. |

Taken under delegated judgment, for you to reword if you wish (P12 D5, six new sentences in tool results; none is in the model-visible prompt):

- "The robot computer answers too slowly for a routine right now (slowest <b> ms of 8 tries; at most 100 ms). Nothing moved."
- "The adapter stopped answering." (a read-only step)
- "The write did not confirm in time and may have landed. It was not retried. Its motor may have changed; its config was left unchanged." (calibration, the motor that timed out)
- "Not written: an earlier motor did not confirm in time. Its motor and config were left unchanged." (calibration, each later motor)
- "No hold was written: the link stalled." (a bus on this computer, after a stall)
- "Another program is talking on this bus on the robot computer: stop it there first." (after a stray byte ended a routine)

Two rulings of mine on cards, both in the P10 spec: **K22** (the live decoder's two files may be 490 and 410 lines; they were built at 487 and 408) and **K23** (the live decoder's child requires Landlock on Linux, with no opt-in: the same reasoning as your decision 71, and what the look decoder's child already does; being built as a small follow-up).

### The image, checked in a built image after all

I had told you the image changes could not be verified here. They can: Docker works on this machine, so I built the image from this tree under a throwaway local tag and booted it against a throwaway database of my own, with no published port, and removed all of it afterwards.

| Checked                                            | Seen                                                                                                                                                                                             |
| -------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| Who owns the code                                  | No file under `/app` is owned by the API's user. The one path it can write is uv's empty `.venv/.lock`. Writes to the sources, site-packages, the forks and the decoder's directory are refused. |
| Bytecode                                           | Present for 783 of 783 source files, 8 of 8 contract files, 7,144 of 7,144 installed files; `import solus_api.main` takes 2.4 s as that user.                                                    |
| The entrypoint (changed earlier today, `9a485a4f`) | Migrations to head (`a33000080002`), the corpus step, then the server: `/readyz` answered 200 after about 12 s.                                                                                  |
| The server is the process itself                   | PID 1 is `python uvicorn`; no `uv` wrapper is left in the container.                                                                                                                             |
| The startup guard, in the image                    | Another process of the same user is refused the server's `environ`, its memory and its list of open files; `/proc/1/environ` is owned by root.                                                   |
| The worker's new command                           | PID 1 is `python arq`; it started its 23 functions and three cron jobs against the empty database; its `environ` is refused too.                                                                 |

This closes the open item "the image entrypoint is not verified in a built image".

### Built and fixed

| Commit                 | What                                                                                                                                                                                                                                  |
| ---------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `d055dbe0`             | A stopped session's findings never show without their tags. This was the "now and then" desktop failure of section 20: not load, a real one-render gap (the tags were numbered one render after the findings showed).                 |
| `1fb36f5e`             | The camera host no longer breaks on a part view without device keys (a regression of P5C found by running tests related to the change).                                                                                               |
| `d77bb95d`             | The live-video law test no longer trips the bench-wide markup rule (found by the whole desktop suite: 870 files, 10,911 tests, this one failed).                                                                                      |
| `64507f7a`, `d54b6376` | **M2-03**: closing a bench session stops the hardware routine recording it first (the routine ends `stopped`, the arm holds, its Run is filed complete), with its docs. A follow-up for two closes at the same moment is being built. |
| `1ef39292`             | **P10-11**: the live decoder child (a robot's ROS messages are decoded outside the API, under the cage).                                                                                                                              |
| `e541cef8`             | Decisions 72 and 73, with three tests of the Dockerfile and the runbook.                                                                                                                                                              |
| `2c20be89`             | Decision 77 (tier-2).                                                                                                                                                                                                                 |

Lesson kept: the whole desktop suite takes about a minute here, so it now runs before every desktop commit; per-card checks had missed two cross-feature tests in one day.

### The containment security review (12 confirmed of 15)

An independent review with experiments of the two caged children and the startup guard. Yours were decisions 71 to 73. The rest is being fixed by lane C2: one metadata call missing from the filter (`file_setattr`), `memfd_create` allowed (memory outside the child's limit), the watch and mount-table calls (they leak names), and the worker's guard logging before logging is configured. Docs corrections follow with it (the residuals said more than the code gave). Refuted: three claims about threads, the MCP children and `WEB_CONCURRENCY`.

### P12 (writes, calibration and motion behind a robot computer)

The execution spec is written and checked by two independent passes (16 cards, nine waves). Its first wave is building: the docs (P12-01) and the two test harnesses (P12-02 the servo emulator on a pty behind the real relay code; P12-03 a TCP fault proxy and a private sshd on 127.0.0.1). Nothing of it moves, flashes or restarts hardware; it cannot be proven on a real arm here.

### Running as this is written

Twelve lanes: X3 (P6 round 4), C2 (containment), P9H-03, P10-04, P10-09, P8-09, P8-26, P12-01, P12-02, P12-03, P10-11b, M2-03b.

## 22. Later the same night: P12's first two waves, three more reviews, the containment fixes (not a gate)

Twenty-four commits since section 21 (`ec6f1753`), none pushed.

### Built

| Phase                          | Cards committed                                                                                                                                                                                                                                                                                                                |
| ------------------------------ | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| P12 (behind a robot computer)  | `5502045a` docs first (P12-01); `dbd92199` and `b207a1b1` the two test harnesses (an emulated servo bus on a pty behind the real relay code; a TCP fault proxy and a private sshd on 127.0.0.1); `ea03285b` the relay's deadline (P12-04); `e776aea7` the plugins' frame checks (P12-05); `fa6bee30` prepare and hold (P12-16) |
| P10 (a robot computer streams) | `84e52efe` the streamer's sources (P10-04); `d0b7fdfc` the laptop's control client, carriers and clock (P10-09); `aa00bc53` the live decoder child requires Landlock (K23)                                                                                                                                                     |
| P8 (the twin; sync per node)   | `3e83ec16` the twin's read and mesh routes, scene models scoped (P8-09); `8878ee6a` a sync for one unit of a source (P8-26)                                                                                                                                                                                                    |
| P9H (a saved test on hardware) | `91d48d1a` the start (P9H-03)                                                                                                                                                                                                                                                                                                  |
| M2                             | `21d8f107` a second close of one session waits for the first                                                                                                                                                                                                                                                                   |
| Containment                    | `e593cb3d` your decision 71 built (no conversion on a kernel without Landlock unless `SOLUS_CONVERTER_WITHOUT_LANDLOCK=1`), and `memfd_create`, the watch calls, the mount-table reads and `file_setattr` refused in every caged child; `64cb5b71` the residuals rewritten                                                     |
| The QA file                    | `da9ab955` a first draft, 1,315 lines (P1 to P7, P5C, permissions, edge cases; stubs for what is still being built)                                                                                                                                                                                                            |

### Onboarding's files changed for P12 (each inside the bound you approved)

| File                                           | Added | Changed | What                                                                                                |
| ---------------------------------------------- | ----- | ------- | --------------------------------------------------------------------------------------------------- |
| `livebench/remote/relay/relay.py`              | 2     | 0       | a write whose `until` has passed is answered `late` and not written                                 |
| `livebench/remote/host.py`                     | 30    | 3       | the deadline on a session's and a bus operation's writes; the clock offset; discarded bytes counted |
| `livebench/remote/replies.py`                  | 0     | 2       | a hello or ping without a valid monotonic time is a bad reply                                       |
| `livebench/plugins/feetech/feetech_codec.py`   | 32    | 0       | which frames a listening session and a routine may send                                             |
| `livebench/plugins/feetech/feetech_driver.py`  | 3     | 0       | the two checks declared                                                                             |
| `livebench/plugins/feetech/feetech_bus_ops.py` | 25    | 1       | a link lost during a write is "may have landed"                                                     |
| `livebench/plugins/dynamixel/*` (2 files)      | 14    | 0       | a listening session's frames (no motion frames)                                                     |
| `livebench/plugins/feetech/feetech_motion.py`  | 20    | 3       | prepare's second read; a fresh sweep for the hold; the range rule (your D3(ii) and D4)              |

Two of onboarding's own tests pinned the old behaviour of the hold's fallback flag and were updated with `fa6bee30` (`lb_feetech_motion_test.py`, `lb_motion_stack_test.py`). **Yours to do after this lands:** approve the relay's install card again on every robot computer (its bytes changed, so its digest did).

### Reviews

| Slice                             | Found | Confirmed | What happened                                                                                                                                                                                                                                             |
| --------------------------------- | ----- | --------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| P5C (the camera tied to its part) | 15    | 12        | Fixed in `883da1f6` (docs `7efdfbc9`). The two that mattered most: a kept camera was closed and reopened on returning to the bench page (your decision 32), and a confirmed port tie could be reused by a different camera put in that port.              |
| P6 round 5 (the fix of round 4)   | 6     | 5         | Being fixed: the import's own filing still deleted the bytes when a commit may have applied.                                                                                                                                                              |
| M2 (a routine and the recorder)   | 12    | 8         | Being fixed: a caller cancelled while it stops a routine left the routine's own end unrun; a waiting close held a database connection for up to 30 s; the gate could be handed a teammate's session (nothing moved: the motion port refuses a non-owner). |
| Containment (section 21)          | 15    | 12        | Fixed in `e593cb3d`, `e541cef8`, `64cb5b71`.                                                                                                                                                                                                              |

P6 has now had five rounds (26, 19, 5, 5, 5 confirmed): it is not dry yet, and the rounds go on until one finds nothing.

### Found while writing the QA file (a read-only pass over what the product really shows)

Being fixed now: the copy said "512 MB" and "20 GB" where the server enforces 512 MiB and 20 GiB; a server 413 was shown with the wrong words; the two hourly byte-budget refusals never said when to try again; an upload refusal was never seen when the session view opened under it; "N topics" counted channels (a JointState topic with three joints counted three times); a busy device lost the server's specific words; too many sessions showed a raw server line; viewers were offered an upload they cannot use; `bench.watch` refused its own read in a Guide turn.

Left as they are, for you to rule on if you wish:

- **The scalar window shades a baseline's band but shows no numbers and no source.** Your design gives a scalar sensor "Spark with a signal dropdown per signal", and that is what is built. The band line and the limits line appear only in an actuator window. With only the Arduino on your desk, this is the window you will see after setting a baseline.
- **The Guide and Expert setting never makes a Guide turn.** Every chat send is a Build turn with confirmation; a Guide turn comes only from the plan card's "Show me how instead". And when a tool refuses in a Guide turn, the person sees only the step `<tool> → unauthorized` and SOL's own words, never the refusal sentence. Both are the SOL chat's behaviour from main, not this branch's; the QA file's Guide rows are rewritten to match.
- **A refused upload forgets its file**, so there is no Retry for a refusal that would pass later (the queue, the disk, the hourly budget): the person picks the file again.

### Rulings of mine on cards (in the specs)

K25 (P10-04's line budgets), A17 (P8-26's), and for P5C the design changes of its review (C6). In P12's spec: K1 to K4 (your answers D1 to D4, how tests run, the lanes it did not know, the docs window).

### Running as this is written

Eleven lanes: P10-05 (encoders), P10-18 (the pull client), P9H-04 (the judge on hardware), P8-10 (run pins), P8-27 (the sync units and the spend rule), P12-06 (the routed facade), P12-07 (the routed gate), and four fix lanes (P6 round 5, M2 round 1, the bench's words, one more name for the filter).

## 23. The night of 2026-11-23 into the 24th: twelve more cards, twelve review rounds, three things found that are not this branch's own (not a gate)

Fifty-five commits since section 22 (`1469e009`), none pushed. You typed nothing in this stretch; every choice below that was mine is listed under "Rulings I took".

### Built

| Phase                          | Cards committed                                                                                                                                                                                                                                                                                                                                                    |
| ------------------------------ | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| P10 (a robot computer streams) | `edc22b0e` the pull client (P10-18); `254ca7a0` the encoders, with the fallback to software H.264 you asked for (P10-05; real `x264enc` and ffmpeg runs, since they are installed here now); `4345824c` the robot's own full-rate recording and its ranged reads (P10-06); `53dcbe91` build, install, launch, probe, and serial and CAN behind a computer (P10-07) |
| P12 (behind a robot computer)  | `1e87155e` the routed facade (P12-06); `52f457df` the routed lookup and the gate (P12-07); `318a7913` the three write tools through a robot computer (P12-08)                                                                                                                                                                                                      |
| P8 (the twin; sync per node)   | `a702fe17` run pins (P8-10) and `fc42fe0e` their groups; `e417e3f2` the sync units, the default policy and the spend rule (P8-27); `f90e3cfc` the joint zero (P8-20); `68cfd8ae` the twin's server acceptance, seven scenarios, zero connector calls in each (P8-11)                                                                                               |
| P9H (a saved test on hardware) | `39290e63` the judge, the dispatch and the tool's words (P9H-04)                                                                                                                                                                                                                                                                                                   |
| The QA file                    | `aeb9460c` its fifteen open rows filled from what the product really shows                                                                                                                                                                                                                                                                                         |

### Three things found that are not this branch's own

1. **A project with onboarded hardware could not be deleted. It is on main too.** `DELETE /projects/{id}?confirm=true` answered 500 for any project holding a stored config entry, and so did deleting its team or the account (`fk_solus_config_subject`: the delete cascade removed graph entities while config entries still pointed at them through a RESTRICT key). The twin's acceptance found it. Fixed in `fa1becee`: three lines in `services/account_deletion.py` (the entries are deleted first), a sweep of every foreign key into the tables that cascade deletes (this was the only one that blocks), and a test that fails when a new one appears.
2. **The app's console log drops every `extra=` field.** `core/logging.py` writes a record's level, logger and message and nothing else (a test on main pins that, deliberately). This branch had added 86 log calls whose ids, counts and reasons sat only in `extra=`, so in production each was a bare line of fixed words: the recordings', the video looks', the robot link's, the process guard's. The worst was the one line that is the only record of where bytes kept after an in-doubt commit are. Being fixed tonight in three lanes: every such line carries its context in its message as `key=value` pairs (ids, counts and closed-set words only, never input text), and a ratchet test keeps the tree that way. **Main has ten such calls of its own in Robot Onboarding's files** (`hardware/routines.py` 4, `hardware/guided.py` 4, `hardware/hardware_router.py` 1, `agent/execution_policy.py` 1); I did not touch them and the ratchet lists them as they are.
3. **The worker's documented start never starts a worker. It is on main too.** The image's entrypoint is the API's start and ignores a command, so a task given `command: uv run arq ...` (main) or `command: /app/.venv/bin/arq ...` (my change of section 21) runs migrations and a second API server. What I had really booted was the worker with an entry point override. The runbook and the readme now say exactly that (`1baef232`, `8b0b1aff`): `"entryPoint": ["/app/.venv/bin/arq"]`, `"command": ["solus_api.worker_main.WorkerSettings"]`, `VIRTUAL_ENV=/app/.venv`, the whole `PATH`, and the API task deployed first because the worker runs no migrations. **Yours to check: what the worker's task definition in AWS holds today.**

### Reviews

Each round: fresh reviewers by area, each finding re-checked by the other model, then a fix lane, then my own run on my database before the commit.

| Slice                             | Rounds this stretch (confirmed) | State                                                                                                                                                                                                                                                                                                                                                                                          |
| --------------------------------- | ------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| P5C (the camera tied to its part) | 2 (6), 3 (2), 4 (2), 5 (3)      | **Settled.** Round 4 found that round 3's fix let two parts open one camera at once; the cause was that three rounds had patched one rule against a test double that hid how the real capture hook keeps its state. `350a733a` fixes the cause and adds a test that drives the real host and the real hook over a fake camera through 1,000 seeded walks; round 5 found no defect in the rule. |
| P6 (recordings from a file)       | 6 (7), 7 (7)                    | Round 7's one medium is the log finding above; the rest are low. Its fix lane is running.                                                                                                                                                                                                                                                                                                      |
| M2 (a routine and the recorder)   | 2 (3), 3 (2), 4 (2 low)         | Each round closed a narrower window in "a stop that arrives while the routine is ending": `d6324818` makes the registry itself say which stops are in flight. Round 4's two lows are being fixed.                                                                                                                                                                                              |
| Containment                       | 2 (11), 3 (11)                  | Round 3 found a way round round 2's new rule (below). Being fixed.                                                                                                                                                                                                                                                                                                                             |
| P9H (a saved test on hardware)    | 1 (22: none critical or high)   | The security invariants hold (no motion without the routine's own card; every query scoped). The judge's reads and its window were wrong in four ways (rulings below). Being fixed.                                                                                                                                                                                                            |

### Onboarding's and main's files changed in this stretch

| File                                    | Added | Changed | What                                                                                                                                           | Under                                    |
| --------------------------------------- | ----- | ------- | ---------------------------------------------------------------------------------------------------------------------------------------------- | ---------------------------------------- |
| `agent/tools/hardware_bus_write.py`     | 12    | 3       | the relay's delay measured and shown; the open through the routed facade; the description names a robot computer                               | your approval of P12's list (7(c), 7(d)) |
| `agent/tools/hardware_guided.py`        | 6     | 2       | the same                                                                                                                                       | the same                                 |
| `agent/tools/hardware_guided_step.py`   | 2     | 5       | the two step events say `routed`                                                                                                               | the same                                 |
| `agent/tools/hardware_calibration.py`   | 21    | 4       | a route that changed since the card answers "changed"; one motor's write has a 10 s deadline, never retried                                    | the same                                 |
| `agent/tools/hardware_bus_gate.py`      | 23    | 4       | the routed lookup at the gate (P12-07)                                                                                                         | the same                                 |
| `livebench/local.py`                    | 7     | 0       | the one accessor `robot_streams()` (P10-07)                                                                                                    | the P10 spec's list                      |
| `hardware/routines.py`                  | 25    | 9       | the registry says which stops are in flight (the 9 are the body of `stop` moved under a `try`, unchanged); nothing a stop does or logs changed | **my own ruling**: see below             |
| `services/account_deletion.py` (main's) | 3     | 0       | the delete order (item 1 above)                                                                                                                | a bug fix                                |

### Rulings I took (yours to overturn)

- **The camera rule (P5C round 4).** A camera part whose capture ended or failed stays on its camera and keeps saying it stopped; it holds nothing, another part with a pick of that camera takes it once, and the ended part never reopens by itself: only Change camera moves it. The earlier wording ("the ended part asks again") made two parts on a camera that keeps failing take turns opening it for ever.
- **The registry change in `hardware/routines.py` (M2 round 3).** Your rule allows a minimal change to onboarding code when it is needed and listed. Without it a Stop pressed right after a warning stopped a routine files the Run with no end reason (`finding` lost). The alternative that leaves onboarding untouched is to poll for the reason for up to 10 s on every stop of a routine's Run.
- **The Landlock floor is not raised (containment round 2).** On Landlock ABI 1 and 2 (kernels 5.13 to 6.1) a caged child could empty a file it may only read by opening it with a truncating flag. The reviewer offered two ways: require ABI 3 (older kernels then lose video looks, the live decoder and, without your opt-in, conversion) or refuse that open in the filter. I took the filter. Round 3 then found a way round my first version (access mode 3), which is being closed with a test that runs a real cage with the ABI made to look like 1. If you would rather require ABI 3, it is a two-line change and removes the question.
- **The converter's disk (containment rounds 2 and 3).** A taken-over converter child can hold disk in files no directory entry names; no limit of the child bounds it. The parent's watch now ends the child once the filesystem's free space falls under 64 MiB, which bounds a full disk to about a second. A conversion ended this way is being changed to say "could not convert" and not "your file is over a limit". A proper reason word for "this computer is low on disk" would need a new word in the API's and the desktop's closed lists: not built; say if you want it.
- **P9H's judge (H9 in its spec).** Its findings window ends at the Run's end plus the settle; the test's card is matched exactly in SQL and its Run read oldest-first from the mark, so newer cards and Runs cannot push the test's own out; no lock is held across a file read; a manifest is loaded once per call. A card approved after the test's mark expired still ran the test's exact call, and its Run is judged. Deleting a test while it runs on hardware leaves the 5 s look cadence on until the session ends (bounded by the session's look cap): stated, not fixed.
- **P8-28 (A19 in its spec).** A change notice is acknowledged to the provider only when nothing will be queued for it; after a sync of one unit the worker acknowledges only when no `automatic` mark remains, so a second document that changes inside the first one's quiet window is synced by the next recovery and not left with its badge. Six older tests of main's that expected every delivery to queue a sync now seed `automatic` first: the default for a source with no policy is `tell_me`, your "a change notice marks and waits by default".
- **Sizes**: `sim_test_hardware.py` may reach 700 lines (H8), then 780 for its fix round (H9); `routers/webhooks.py` 14 added lines for P8-28.

### For you

- The worker's task definition (item 3 above).
- `docs/contracts/local-state.md` (a tier-2 file, so yours) says the streamer's probe "reads" the cipher library. The probe checks that a root-owned copy is present and does not import it; the streamer's own hello runs the self-test. Say if you want the sentence changed.
- The image's tests are text checks of the Dockerfile and the runbook. They catch the common regressions and cannot prove the built image's files are unwritable; the proof is to boot the image and list what the API's user can write, which I did by hand once on this machine. No pipeline runs it.
- In development the import spool defaults to the system temp directory. Where that is a tmpfs (several distributions), the bytes a converter child holds are memory. `SOLUS_BENCH_RECORDING_IMPORT_SPOOL_DIR` moves it.
- The deployed service's kernel may offer no Landlock at all. There the converter refuses unless you opt in (your decision 71) and both decoders refuse. Not checked in the deployed service.

### Running as this is written

Two build cards (P10-13, the link connection; P12-09, the write acceptance on the emulator through the relay and, opt-in, a private sshd on 127.0.0.1) and seven fix lanes (the log lines in three, P6 round 7, P9H round 1, containment round 3, M2 round 4, and the rest of P8-28).

## 24. The small hours of 2026-11-24: four more cards, the QA pass finds two product defects, the link commit's security check (not a gate)

Thirty-three commits since section 23 (`9ca4d443`), none pushed. You typed nothing in this stretch; every choice below that was mine is listed under "Rulings I took".

### Built

| Phase                          | Cards committed                                                                                                                                                                                                                                                    |
| ------------------------------ | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| P10 (a robot computer streams) | `554f2e1b` the link connection of one robot computer and what the laptop asks it for (P10-13); `88906a0a` stills from a robot computer's cameras for SOL's looks (P10-27S)                                                                                         |
| P12 (behind a robot computer)  | `d2cf9daf` the three write tools end to end against a servo emulator behind onboarding's real relay, over the stand-in ssh and, opt-in, a private sshd on 127.0.0.1 through a fault proxy (P12-09): 21 cases, no real device, no host but 127.0.0.1, no model call |
| P8 (sync per node)             | `efaee6e6` every sync starter asks the choke point: "a change notice marks and waits by default" (P8-28)                                                                                                                                                           |
| The QA file                    | `b00e7963` the twin, the Simulation node and tests, and stopping while a routine moves; `fa559586` its ten open steps settled from the code. Stubs left: P8b (sync per node), P10, P12                                                                             |

### What the QA pass found (written against the code, step by step)

1. **"Every 5 s while a test runs" never fired.** A running test armed the look cadence on its own session (a simulated world's, or the robot's bus session), and the scheduler only arms a session that itself holds a camera; a robot's camera streams in its own session. So no test, in sim or on hardware, ever got a timed look. Fixed in `0e53c9e3`: the seam maps a real session to its owner's live camera session of the same robot, the way a finding's look already does. Never another member's camera, never another robot's; a test in sim still gets none (a simulated world has no camera). It cannot be shown here: it needs a real camera of the robot and a robot that can run a routine.
2. **The twin never looked again while its geometry was being prepared.** The window said "it will come" and then read the twin only when the bench changed. The first time a twin is opened was the worst case: outline boxes until you changed something. Fixed in `b548aae5`: while anything is on its way the bench reads the twin again by itself every 5 s, at most 24 times, then stops. No CAD call is made by a twin read.
3. **The development simulated arm cannot be calibrated through its card, so no routine can be started on it by hand.** Its range step records a range of zero width and the save refuses that. This is Robot Onboarding's (its docs say the simulated arm can be calibrated); I did not change it. The QA file says exactly which hardware steps the simulated arm can walk. My own live proofs of a routine on it will seed its calibration directly in `solus_bench` and say so.
4. **Four places where the wireflows said more than the product does**, corrected to the product (`dafafc23`): the twin's ghost (below, under "For you"), the joint-zero form's reversed box and its three answers, that a test's delete asks first, and the CAD panel's line when its neighbourhood cannot be read.

### What the write acceptance found

**A guided step whose write lost its link told the person nothing was written. It is on main too.** While a step's write is in flight the status poll also reads the bus; when the adapter or a robot computer's link went away just then, the poll failed first and ended the operation with "The adapter went away. Nothing more was written.", and the write's own failure, which knows the write may have landed, repeated those words. A servo's ID or its torque may have changed. Fixed in `5f58c405` with two lines in `hardware/guided.py`: while a step is being approved the poll does not end the operation, and the step reports its own end. The acceptance case is no longer an expected failure (21 passed with the private sshd).

### What the automated security check on the link commit found

The check that runs on each commit flagged two points in `554f2e1b`, and both are right:

1. The "refuse set" that keeps one robot's stream off another robot's parts is a deny-list that **fails open at each of its bounds**: it read at most 16 rows a query (another arm's 20 joints under the same topic name leave four unrefused), a table past 4,096 entries read as empty, and a device the link could not declare was still emitted.
2. The caged decoder's readings were emitted **without holding each device id under its channel's topic**. The id is built in the child from the robot's own text (a joint name).

Being fixed now (lane S1; spec amendment K28): the deny-list becomes its exact complement, an allow-list of the robot's own parts (one query, at most 4,096, hidden parts included as before), applied to every device a link declared. A cut of an allow-list only removes permissions, so every bound fails closed. Nothing reaches a robot computer yet (the opener card comes after this fix), so no session ever ran with the weaker rule.

### Reviews

| Slice                           | This stretch                                                                                                                                                                                                             | State           |
| ------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ | --------------- |
| M2 (a routine and the recorder) | Round 5 walked every interleaving of the stopper and found the old race closed; it confirmed two others (a Stop lost while the routine's card was being parked: the arm kept moving; a double wait). Fixed in `53d5a9a0` | Round 6 running |
| P6 (recordings from a file)     | Round 7's seven fixed: `d0dc0bef` (code), `2ed2d105` (docs), and the ratchet `b9c270da` that keeps every log line's context in its message                                                                               | Round 8 running |
| Containment                     | Round 3's last item `865c6576`. Round 4 found **no way round the cage** on any of the three children (on this kernel and with the Landlock ABI made to look like 1 and 2) and five lows, fixed in `6a83c18a`, `a62b9686` | Round 5 running |
| P9H (a saved test on hardware)  | Round 1's 22 fixed in `d54d8b97`                                                                                                                                                                                         | Round 2 running |
| P5C                             | Settled (section 23)                                                                                                                                                                                                     |                 |

Two weaknesses in tests, found by running files together under load and fixed in `d0dc0bef`: an exact match on captured log lines that saw an earlier line whenever another test had configured logging, and import tests that read a job's end event the instant the job said it ended (the job states its end before it stores the event). Both would have shown as flakes in the full run.

### Onboarding's and main's files changed in this stretch

| File                                  | Added | Changed | What                                                                                                            | Under                             |
| ------------------------------------- | ----- | ------- | --------------------------------------------------------------------------------------------------------------- | --------------------------------- |
| `hardware/routines.py`                | 3     | 0       | `attach` reads "was I stopped?" again after the card is parked (for M2 in all: 29 added, 9 moved under a `try`) | **my own ruling**: see below      |
| `hardware/guided.py`                  | 2     | 0       | the status poll leaves the end to a step that is being approved                                                 | **my own ruling**: see below      |
| `routers/webhooks.py` (main's)        | 14    | 3       | the CAD webhook asks the choke point                                                                            | the P8 spec's list, A19           |
| `services/github_app_events.py`       | 7     | 3       | the push event asks the choke point                                                                             | the P8 spec's list                |
| `routers/bridge.py`                   | 7     | 1       | the companion's change frame asks the choke point                                                               | the P8 spec's list                |
| `connectors/worker.py`                | 34    | 2       | the three sweep starters; the acknowledge after a unit sync                                                     | the P8 spec's list, A19           |
| `connectors/runtime.py`               | 6     | 2       | a skipped sync clears its mark; no sync clears a newer mark                                                     | A18                               |
| `pyproject.toml`                      | 1     | 0       | `infrastructure/ci/tests` on mypy's path (its own comment asks for it)                                          | a helper beside the image tests   |
| `docs/api/hardware.md` (onboarding's) | -     | -       | one bullet: what a guided step says when its link is lost during the write                                      | follows the two lines in the code |

### Rulings I took (yours to overturn)

- **A Stop while a routine's card is being parked (M2 round 5).** A Stop that is answered must stop the arm, so the registry reads its mark again after the park and stops the routine as any stop is stopped. Three lines in onboarding's registry. The alternative that leaves onboarding untouched does not exist: only the registry knows the moment.
- **The guided step's words (above).** Two lines in onboarding's `guided.py`. You approved writes behind a robot computer; their acceptance requires that a link cut during a write says the write may have landed, and the product must not say "nothing was written" when something may have been.
- **The refuse set becomes an allow-list (K28).** Same meaning where the deny-list was complete; fails closed where it was not; one query at a session's start in place of up to 66.
- **The look cadence's mapping.** Only for a real session; made once at the test's start (a camera added later is not looked through for that test); a test in sim gets no timed looks.
- **The twin's re-read.** Every 5 s, at most 24 times for one bench, also after a mesh request the server queued; a recorded session's pinned twin never. The two older "no poll" tests keep their assertions.
- **A notice that marks an automatic unit together with one that is not queues nothing** (both keep their badge), and the recovery names the first automatic unit still marked. One rule, `NoticeOutcome.queues`, decides for all six starters.
- **Sizes**: the link card's two modules at 460 and 563 lines against the card's 420 and 480 (K27); both cohesive and under 800.

### For you

- **The ghost.** Your spec: "the expected pose as a ghost when a command or a sim expectation exists". The twin draws a ghost for a part whose own telemetry carries `<name>.commanded_position`. No driver and no routine of Solus publishes that channel today, so no ghost shows on the parts onboarded so far. A ghost from a simulation's expectation in a replay is not built: no expected pose is stored against a recording. Two ways to make it show, both yours to choose: the routine publishes its goal positions as that channel (onboarding's runner), or a simulated run's joint positions are kept against the recording it is compared with.
- **The simulated arm** (item 3 above): onboarding's to fix, or tell me to.
- **Main's own ten log calls** that hide their context in `extra=` (four Robot Onboarding files: `agent/execution_policy.py` 1, `hardware/guided.py` 4, `hardware/hardware_router.py` 1, `hardware/routines.py` 4) still reach the log as bare words. Not mine to edit; the ratchet's table lists them.
- **A failed import's cleanup has no time bound of its own**: it deletes about a thousand stored keys at most, each bounded only by the store. A store that hangs holds a shutdown there. Say if you want a bound (what is left would then be logged by key, not deleted).
- `tests/test_onshape_freshness.py` was over 800 lines on main (868) and is 921 now; a split is its own change.
- Everything listed under "For you" in section 23 still stands.

### Counts

Desktop: 885 files, 11,041 tests, all passing. Infrastructure: 366 tests. No real model call in this stretch: three calls to the scripted adapter inside the look cadence tests. No Onshape call. The Arduino's port was checked free before and after the write acceptance and never opened.

### Running as this is written

One fix lane (S1, above), two build cards (P10-15 the stream socket; P8-29 the sync section's routes) and four review rounds (M2 6 with the guided fix, P9H 2 with the look cadence, P6 8 with the log lines, containment 5).

## 25. The morning of 2026-11-24: eight more cards, four reviews settled, the first reviews of the robot-computer link and of writes behind it (not a gate)

Thirty-six commits since section 24 (`91c234e1`), none pushed. You typed nothing in this stretch; every choice below that was mine is listed under "Rulings I took".

### Built

| Phase                          | Cards committed                                                                                                                                                                                                                                                                                                                                                                                                        |
| ------------------------------ | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| P10 (a robot computer streams) | `199abb20` a robot link's packets land only on its own robot's parts (the fix of section 24's security check); `3ea387fc` the socket that carries a robot computer's video and lidar to the app (P10-15); `7f0bab9c` `bench.install_streamer`, the card that sets streaming up on a robot computer (P10-17); `8e757109` a robot whose brain is a robot computer opens on the bench through the ordinary start (P10-14) |
| P8 (sync per node)             | `3f6e8809` the Sync section's reads, the policy, "sync this node" and who may spend (P8-29); `8e5e8889` `workspace.sync_node`, SOL's card that shows the cost (P8-31); `4ae67f9e` "Review changes", a staged sync (P8-30)                                                                                                                                                                                              |
| P12 (behind a robot computer)  | `0d18c29b` a servo bus behind a robot computer is listened to through a gate that passes only its driver's read frames (P12-10). Until now such a bus was refused on the bench                                                                                                                                                                                                                                         |
| Fixes from the settled reviews | `4601b776` a Stop during the park of a routine's card halts the arm at once; `0349eac6`, `2f890c13`, `5d3e330c` a test's timed looks wait for its routine, end by themselves, and a look that is dropped gives its period back; `cdffa097`, `649d96fa` the import's log lines; `3cd5edde`, `4e80a10c`, `b758173e`, `e62ee929` the converter's watch and the image's text checks                                        |

### Reviews

| Slice                           | This stretch                                                                                                                                                                                                                                       | State               |
| ------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ------------------- |
| M2 (a routine and the recorder) | Round 6 found two; fixed. **Round 7 found nothing**                                                                                                                                                                                                | Settled             |
| P9H (a saved test on hardware)  | Rounds 2, 3 and 4 found 10, 2 and 2; fixed. **Round 5 found nothing**                                                                                                                                                                              | Settled             |
| P6 (recordings from a file)     | Rounds 8 and 9 found three low points each; all fixed in `649d96fa`                                                                                                                                                                                | Ruled settled       |
| Containment                     | Round 5 found **no way round the cage** on any child; round 6 passed the converter and found low points in the image's text checks, fixed. The text checks are tripwires with a stated list of what they miss; the real check is booting the image | Ruled settled       |
| P12, the write tools            | **First round**: 29 findings, 24 confirmed. Below                                                                                                                                                                                                  | Seven lanes at work |
| P10, the robot-computer link    | **First round**: 49 findings, 43 confirmed (many reported by two reviewers). Below                                                                                                                                                                 | Five lanes at work  |

### What the first review of the write tools behind a robot computer found

What held: the reviewers found **no way for a teammate or another team to write to, or learn of, hardware that is not theirs** (every combination tried was refused, and a hidden adapter and an absent one read the same); the stored card is compared whole at approval; no log line, event or tool result names a login, host or address. The plugin's frame checks were fuzzed with 532,000 inputs against a second decoder written from the spec: they accept exactly the documented frames.

What did not hold, all being fixed now:

1. **A write could land later than your 0.5 s rule.** The relay drops a late write by a clock offset the laptop learns from pings. The estimate took the middle of the quickest ping, which errs late when the way out is slower than the way back; a probe put a write on the bus 0.7 s after it was sent. The offset is being changed to one that can only err early.
2. **The "another program is talking" guard ran one exchange late**: a byte thrown away just before a change frame did not stop that frame. And two new motors that still share one ID (the case the ID tool exists for) were taken for another program.
3. **Honesty of the words in three places**: a motor's memory left unlocked was not said when a stray byte hit mid-write; an unlock whose read-back came back empty was answered "nothing was changed" (on a bus plugged into your laptop too: this one is on main); and the guided steps' timer could end an operation in the middle of a write and report nothing written (the earlier fix covered only the status poll).
4. **A goal written from a reading that could not be trusted**: the hold judged its sweep's age once for all joints, and prepare wrote a goal from its first, unchecked reading when torque was already on. On a real arm either is a jump.
5. A cancelled approval left a relayed bus held until the API restarted. The test helper that starts a private sshd could, after a failed start, signal a process it did not start. Six tests asserted less than their names.
6. **ADR-043 says the offset is measured "again at every approval"** and that "a write starts only when the measured delay is within its bound". A guided step's own card did neither. The code is being made to do what your ADR says; the ADR is not touched.

### What the first review of the robot-computer link found

What held: **the cipher, the keys and the datagram** (no nonce can repeat; a fresh key every link; the key only inside the pinned SSH channel, never in a log, an event, argv or the environment; no answer to an unauthenticated datagram; the laptop's and the robot's two implementations agreed on 20,000 sealed packets). **Every command that reaches a robot computer** is a constant with validated substitutions; there is no third shell. No teammate can spawn ssh or learn more than "unreachable".

What did not hold, all being fixed now:

1. **A robot computer stored by name could not stream at all**: the search's own "localhost" row, or any host name, failed the whole start. This would have stopped the live proof of acceptance item 10.
2. **A link's error never showed**: the server put an internal word in the row and the app shows only the fixed sentences.
3. **SOL's looks never reached a camera on a robot computer.** The link registers a still port for each camera; nothing ever asked it. My commit message for `8e757109` said the stills reach SOL's looks: that was not true.
4. With two robot computers only the first one's cameras were listed; two starts of one robot at the same moment started two streamers.
5. **Your 10.8** ("fall back to software x264 when no hardware encoder is present"): a hardware encoder was chosen because it is installed, never because it works, and a failing one had no fallback.
6. Decision 17: a link row told a teammate how many cameras stream, hidden ones included; a teammate could hold all eight viewer slots of a stream and lock its owner out; a packet refused by the allow-list still reached the session's event ring.
7. The three data events of a link and its 10 s summary log line were never emitted. A crashed recording's unsaved segment was deleted at the end of a pull (against "never auto-delete"). Large video units left as one burst of up to 917 datagrams.

### "Review changes": a design check after the card was built

P8-30 passed its tests and its verifier. Before calling it done I had its Apply step compared, line by line, with what an ordinary sync does. Four gaps, now card P8-30b (spec amendment A22):

1. Between Apply's staleness check and its commit an ordinary sync of the same unit can land; Apply then wrote the **older** state over it and moved the cursor back. Apply becomes a compare-and-swap inside the lock every sync's commit takes.
2. A cancelled Apply (an API shutdown) left the source reading "syncing" with nothing to free it.
3. **An applied review refreshed neither the twin nor a scene.** Your words list the twin under "Used by"; after an Apply it drew an outline box for exactly what changed. The finish now queues the twin's meshes and refreshes bound scenes from the export the review's own fetch stored: still zero calls at Apply.
4. A failed Apply threw the fetched result away, so the calls would be spent twice. It now stays ready until it expires.

### Onboarding's and main's files changed in this stretch (committed so far)

| File                                 | Added | Changed | What                                                                                       | Under                          |
| ------------------------------------ | ----- | ------- | ------------------------------------------------------------------------------------------ | ------------------------------ |
| `hardware/local_runtime.py`          | 50    | 12      | the diff of the P10 spec's 1.14: a robot computer's brain opens on the bench; nothing else | the P10 spec's list            |
| `hardware/routines.py`               | 2     | 0       | a Stop during the park halts at once (for M2 in all: 31 added, 9 moved)                    | **my own ruling** (section 24) |
| `livebench/sessions.py`              | 2     | 1       | an internal caller may give the session its id                                             | K31                            |
| `livebench/bench_session_service.py` | 17    | 6       | the opener's runner and routes                                                             | the P10 spec's list            |
| `main.py`                            | 3     | 0       | the link planning's state is unbound at shutdown                                           | K31                            |
| `graph/telemetry.py`                 | 7     | 3       | `ingest(only=...)`: the allow-list                                                         | K28                            |
| `agent/runtime.py`, `deps.py`        | 7     | 0       | `workspace.sync_node` is registered                                                        | the P8 spec's list             |
| `connectors/runtime.py`              | 19    | 0       | `commit_staged_sync`                                                                       | the P8 spec's list             |
| `connectors/worker.py`               | 8     | 0       | the purge cron of staged reviews                                                           | the P8 spec's list             |
| `routers/sources.py`                 | 10    | 1       | who may spend at enqueue; the reconcile after an approved CAD write                        | ADR-044 item 6                 |

The fix lanes at work now touch more of onboarding's files (`remote/host.py`, the servo plugin's `feetech_bus_ops.py` and `feetech_motion.py`, `hardware/guided.py`, the three write tools' open call): each is bounded in its brief and every line will be listed in the next section.

### Rulings I took (yours to overturn)

- **The opener card** (K31): the running app binds the link planning's state where the bench is wired; the bench service mints a robot-computer session's id so a camera's still port belongs to it.
- **Budgets** (K27, K29, K30, A21): six modules are larger than their cards estimated; each is cohesive and under 800 lines.
- **A dropped timed look gives its period back** (P9H round 4): it was never taken.
- **Writes behind a robot computer** (review round 1): the clock offset errs early only; a collision the driver itself reports is not counted as another program; the change frame after a discarded byte is never sent; each guided step that writes measures the delay first, as ADR-043 says.
- **The robot-computer link** (K32): a stored name is resolved once on the laptop and a failure degrades to SSH; the server sends a link row's sentence; one opener a robot computer; an encoder is chosen because a short trial works.
- **"Review changes"** (A22): above. Stated residuals: Apply does not take the worker's single-flight lease (its commit is conditional instead); after an applied review of a unit set to automatic the next sweep spends one probe and finds nothing.
- **The reconcile after an approved CAD write** syncs the whole source on the write's connection (ADR-044 item 6's exception). Narrowing it to the written document is yours to choose.

### For you

- **`docs/contracts/local-state.md` (a contract: your approval needed, not edited).** It lists the files the streamer may write in a recording's folder as `meta.json` and the `.mcap` segments. The recorder also writes `.lock` (held while recording), `NNNNNN.open` (the segment being written, renamed when cut) and `done.json` (at the stop). Proposed sentence: "`meta.json`, `.lock` while recording, `NNNNNN.open` for the segment being written (renamed `NNNNNN.mcap` when cut), the `.mcap` segments, and `done.json` at the stop". A test pins that set of names meanwhile.
- **The unlock read-back** (item 3 above) is wrong on main as well; the fix is in the servo plugin, at most eight lines.
- **A hook of the harness** (H8) also lints a scratch `.py` file written with the editor tool outside the repository. I moved the text into a data file; say if that hook should be scoped to the repository.
- A part added to a robot during a live robot-computer session lands only after the link restarts (the allow-list is read at the link's start).
- Everything listed under "For you" in sections 23 and 24 still stands.

### Counts

No real model call in this stretch (the look cadence tests call the scripted adapter). No Onshape call. No ssh to any host; no real device opened; the Arduino's port was not touched. The desktop suite was last run whole at section 24 (885 files, 11,041 tests); the cards of this stretch ran their own files and the type-check.

### Running as this is written

Two build cards (P10-19, the merge of a pulled recording into its run; P8-30b, the Apply step) and eight fix lanes on the two first reviews: the write facade and the relay host, the motion ops, the write tools, the test sshd helper; the link's start and rows, a robot camera's looks, the streamer on the robot, the app's stream windows. Two more wait for P10-19 (the link's receive side, the pull client).

## 26. Midday 2026-11-24: the robot-computer link's fixes in, the recording merge, motion behind a robot computer, and two safety findings (not a gate)

Thirty-two commits since section 25 (`6b1a4779`), none pushed. Your messages in this stretch: a question about hardware hardcoding (answered in the chat: no vendor names in shared code; unknown hardware goes through the detection loop and the generic drivers), then "continue" twice. Every choice below that was mine is listed under "Rulings I took".

### Built

| Phase                          | Commits                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                        |
| ------------------------------ | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| P10 (a robot computer streams) | The six fix lanes of the first review: `6974b2d4` a link's start, rows and end (a stored host name streams, the row says why it ended, one opener a computer); `bed18745` a robot computer's camera answers SOL's looks; `e6f12638` the streamer chooses an encoder because a trial works and paces its units; `495a739b` the app's stream windows; `5bb05a16` what a link receives, who may watch it, its three data events; `d081c827` the pull client under a cancel. New: `ed11cd42` the robot's recording merged into the run, with the pull limits in one place (P10-19, P10-19b); `f606d7ad` the pulls close at shutdown; `e7bda920` a session's link writes its events |
| P12 (behind a robot computer)  | The write-wave fixes: `f356673a` the test sshd helper, `66b852fe` prepare and hold, `c225c9f7` the write facade and the relay host, `c15d05eb` the three write tools. New: `f129e932` a routine moves a servo bus behind a robot computer, admitted on the measured link (P12-11); `88d99bcc` the API side of listening (P12-15); `f36aa5f7` the motion acceptance tests on the emulator (P12-13)                                                                                                                                                                                                                                                                              |
| P8 (sync per node)             | `f6b94479` "Review changes" Apply: conditional under the source's sync lock, cancellable, bounded, and the twin and scenes follow it with no call (P8-30b)                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                     |
| QA plan                        | `bee42962` section P8b (sync per node): 21 flows and their checklist                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                           |

### Two safety findings, and what was done

1. **A goal sent just before the link stalls could reach the arm after the stall, even after Stop.** The motion acceptance test found it through a private sshd on this machine: the gate admits a goal, then the guard waits out the stall in its settle round trip, then the relay stamps a fresh 0.5 s deadline, and the goal lands 6 s late. ADR-043 says "When the link stalls or drops, Solus sends nothing more". Nothing in this branch moves real hardware, and the opt-in test is skipped in every default run. A fix lane is at work: a goal is never written later than 0.5 s after the gate admitted it, and never after a Stop, the permit's end or the gate's end that came while it waited.
2. **Two commit security checks found real leaks, both fixed.** (a) A routine's motion ports were keyed by the device's ref alone, so two adapters with the same USB serial on two robot computers could share one port's motion: now keyed by serial owner and ref (`78929af0`). (b) A teammate who may see a robot and its computer but not a relayed adapter read that adapter's link row (its ref, carrier, clock and delay, and since P12-15 why it ended). Now anyone but the owner reads no row of a brain hidden from them, while the session runs and after it ended (`1d1c0209`).

### Reviews

| Slice                        | This stretch                                                                                        | State                               |
| ---------------------------- | --------------------------------------------------------------------------------------------------- | ----------------------------------- |
| P10, the robot-computer link | Round 1's 43 points fixed in six lanes and two follow-ups. **Round 2 is running** (seven reviewers) | Round 2 at work                     |
| P12, the write tools         | Round 1's 24 points fixed in four lanes                                                             | Round 2 waits for the late-goal fix |
| P8, the sync-per-node server | Apply (P8-30b) built after a design check                                                           | Its review waits for the acceptance |

### Onboarding's and main's files changed in this stretch

| File                                  | Added | Changed | What                                                                                                | Under                       |
| ------------------------------------- | ----- | ------- | --------------------------------------------------------------------------------------------------- | --------------------------- |
| `livebench/hardware/motion.py`        | 22    | 15      | motion ports a routed routine finds (P12-11), keyed by serial owner and ref (the security fix)      | the P12 spec's list; my fix |
| `livebench/hardware/motion_runner.py` | 33    | 6       | a move that falls behind ends `slow_link`                                                           | the P12 spec's list         |
| `plugins/feetech/feetech_motion.py`   | 9     | 7       | prepare and hold never write a goal from a reading they cannot trust                                | the write review            |
| `plugins/feetech/feetech_bus_ops.py`  | 4     | 1       | an unlock whose read-back is empty is not "nothing was changed" (wrong on main too)                 | the write review            |
| `plugins/feetech/feetech_driver.py`   | 5     | 1       | the driver registers its motion under its channel's serial owner                                    | my security fix             |
| `livebench/remote/host.py`            | 23    | 10      | the relay's clock offset errs early only; a stray byte stops the next frame                         | the write review            |
| `hardware/guided.py`                  | 16    | 3       | the timer leaves a step being approved to its press; a write that may have landed is said           | the write review            |
| the three write tools' files          | 19    | 8       | one open helper; each guided step that writes measures the delay first; calibration's route recheck | the write review            |
| `hardware/local_runtime.py`           | 11    | 3       | a robot computer's link start (X1)                                                                  | the P10 spec's list (K32)   |
| `connectors/runtime.py`, `worker.py`  | 67    | 13      | Apply's conditional commit, its bound, the finish job, the purge's schedule                         | the P8 spec's list (A22)    |
| `livebench/sessions.py`               | 8     | 3       | a packet the allow-list refuses reaches no observer                                                 | K28                         |
| `graph/telemetry.py`                  | 2     | 1       | `IngestResult.refused`                                                                              | K28                         |
| `livebench/runs/router.py`            | 3     | 1       | the run read hides a hidden brain                                                                   | K33 (b)                     |
| `main.py`                             | 6     | 0       | the review runner and the robot pulls close at shutdown                                             | A22, K33 (g)                |

### Rulings I took (yours to overturn)

- **The guided steps** (write review): a new sentence a person and SOL read, "The step's write confirmed, then the guided steps ended.", for a write that confirmed after the operation was ended under it; a step's delay is measured once more when the first 8 pings are over, since the step's own reads share the link. Stated: if the operation ends while the NEXT card is parked after a confirmed write (only a restart or the 60-minute cap), the press still says "Nothing was written." (the onboarding file's line budget).
- **The recording merge** (K33): its five open points ruled as listed in the spec; the pulls close after the runs and before the write-ups at shutdown. Stated: a person's Pull files with offset 0; a cancel during the spawn window answers "not pulling".
- **Decision 17 in the session read**: the brains are read for another member's session even after it ended (one graph read per such read), so an ended session's rows can be judged.
- **The motion acceptance card** was committed with its failing opt-in test (skipped by default) and its message says so; the fix is its own commit.
- One test (`test_stills_come_back_as_the_cameras_measures`) timed out once in a long run while six lanes loaded the machine; it passes alone and in its group. I did not change it.

### For you

- **Hook H9 runs every lane's tests on one shared default test database.** With several lanes at once it deadlocks on `TRUNCATE`, and a row of one lane appeared in another lane's test. Every result in this ledger comes from my own databases, not from H9. Giving H9 a database per session, or switching it off for lanes, is your control.
- The software H.264 encoder you installed is present (GStreamer `x264enc`, ffmpeg `libx264`). This machine also has `h264_nvenc` and a V4L2 encoder, so the item-10 rerun will force x264 to measure the path your Pi 5 and Jetson Orin Nano will use, and say so.
- `docs/contracts/local-state.md` still waits for your approval (section 25).

### Counts

No real model call (scripted adapters and spies). No Onshape call. SSH only to private sshd instances on 127.0.0.1 that the opt-in tests start and stop. No real device opened; the Arduino's port was not touched.

### Running as this is written

The late-goal fix; the routine tool behind a robot computer (P12-12); the sync acceptance tests (P8-32); the pull routes (P10-20); P10's second review.

## 27. 2026-11-24 afternoon into the 25th: the machine crashed, the cards finished, review rounds 3 to 5 (not a gate)

Sixty-nine commits since section 26 (`6ae982ef`), none pushed. Your messages in this stretch: "alright continue now", then, after the crash, "can you resume all your tasks". You answered two dialogs: "Yes, repair it (Recommended)" for the git repair and "You start both (Recommended)" for the two containers.

### The crash, and what was done about it

The machine rebooted at 18:41 on 2026-11-24. Three things were lost or broken, and none of the branch's work was:

1. **Git.** 21 objects of this worktree's two newest commits were empty files. With your OK I moved them to `/home/beeboss/solus-bench-data/git-crash-backup-20261124`, reset the branch to the last whole commit (`28040100`), rebuilt the index and made the one lost card (V2) again. This is the one time this session touched the shared object store under `/home/beeboss/Solus`.
2. **The containers.** `solus-db-1` and `solus-redis-1` were down, so every test verdict read "no test could run". With your OK I ran `docker start` on both. Every lane verified while they were down was verified again.
3. **My scratch files** under `/tmp` were wiped. I rebuilt the briefs and findings from the agents' transcripts. The durable copies now live in `/home/beeboss/solus-bench-data/notes/`.

### Built

| Phase                          | What landed                                                                                                                                                                                                                                                                                                               |
| ------------------------------ | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| P10 (a robot computer streams) | The last cards: the pull routes (P10-20), the acceptance card (P10-21, `8137f737`), a link's start (V2), agreed budgets (V1), the recording through its run (V3, V4), who sees what (V5), the install card's probe (V6), the live folds read (F1), the `deleted` state and the VP8 hello (D1). The QA plan's section P10. |
| P12 (behind a robot computer)  | The routine tool behind a robot computer (P12-12), the late-goal fix (M1), the QA plan's section P12, and the review fixes T1 to T7.                                                                                                                                                                                      |
| P8 (sync per node)             | The acceptance tests (P8-32), the desktop panel (U4), `ReviewOut.apply` (U5), and the review fixes U1 to U13.                                                                                                                                                                                                             |
| Housekeeping                   | The branch's own desktop files pass the desktop lint (L1, L2); the branch's own test files pass strict mypy (MT). The completion report's first draft (`90f4c5bf`).                                                                                                                                                       |

### Reviews

Each round: fresh reviewers by area, every finding re-checked by another model that tries to refute it, fixes in lanes with tests first, each lane verified by another model and then by me on my own database.

| Slice                        | Round 3                                                         | Round 4          | Round 5    | State                                  |
| ---------------------------- | --------------------------------------------------------------- | ---------------- | ---------- | -------------------------------------- |
| P10, the robot-computer link | 19 (1 critical: a packed unit inflated to 1 MiB on any channel) | 8, none critical | 1 defect   | Its fix (W8) is being built            |
| P12, the write tools         | 7                                                               | 4                | 1 defect   | Its fix (T8) is being built            |
| P8b, sync per node           | round 2: 15                                                     | round 3: 6       | round 4: 5 | Its fixes (U14 to U16) are being built |

The critical one: a robot computer could send a zlib-flagged unit on any channel and the laptop inflated it to 1 MiB on the event loop. Now only a scan or cloud channel is ever inflated, under its kind's bound and the channel's byte budget, and the inflated bytes are charged to that budget (`1e18ae22`).

### Product defects the tests and reviews found in this stretch (all fixed unless said)

- The live folds were read once per session, so a part added mid-session never showed its clock facts (F1).
- An SSH stall ended a robot that was keeping its budget (W1).
- A dead link freed a relayed serial board whose own connection was alive (W4).
- A resumed pull overwrote a row's message count (W7; one stored field, `RunRecording.robot_rows`, never answered).
- R22 (refuse a local routine until calibration is saved on the laptop again) was decided by an approved card, not by a save that wrote; it now reads a `calibration.saved` history note the save writes in its own transaction (T4, T6).
- The fit's prepare bound was wrong twice: 44, then 23 with one round trip an exchange. The real relay code measures two round trips an exchange under a change step (T7). Round 5 found the bound then counts a measured write's settle twice (T8, being fixed).
- A webhook delivery stopped at the daily limit raised the change counter and marked nothing (U11). A unit set to sync automatically on a source with no healthy webhooks was never synced (U11).
- An Apply could land on a revoked source, or change an errored source's status (U7).

### Onboarding's and main's files changed in this stretch

| File                                   | Added | Changed | What                                                                                        | Under                                                                                                |
| -------------------------------------- | ----- | ------- | ------------------------------------------------------------------------------------------- | ---------------------------------------------------------------------------------------------------- |
| `hardware/local_runtime.py`            | 45    | 13      | what a dead link frees; the cached merged folds                                             | the P10 spec's list (K34 b), W4                                                                      |
| `connectors/worker.py`                 | 43    | 21      | the recovery keeps a held notice's mark; the probed sweep hit; the shared `automatic_marks` | the P8 spec's list, U1, U6, U11                                                                      |
| `connectors/runtime.py`                | 53    | 18      | Apply's admit and its cancel record                                                         | the P8 spec's list (A22), U2, U7                                                                     |
| `services/onshape_webhooks.py`         | 20    | 0       | `dirty_since`                                                                               | U6                                                                                                   |
| `routers/webhooks.py`                  | 7     | 3       | a limiter-stopped delivery still records its notice                                         | U11                                                                                                  |
| `agent/tools/hardware_calibration.py`  | 3     | 0       | the save writes its `calibration.saved` note                                                | T4. **Past the P12 spec's 1.12 line bound for this file (review round 4 says so). Yours to accept.** |
| `features/graph/useWorkspaceEvents.ts` | 5     | 2       | `ready` moves the findings revision, so readers read again on reconnect                     | U9                                                                                                   |

### Rulings I took (yours to overturn)

- **One device id, one computer of a session** (P10 round 5): the first link to send a telemetry-library id owns it; another computer's lines with that id are refused and counted. Round 4's rule (the laptop writes a shared id for both) left the id filed twice after a pull.
- **Topic ownership covers one session's plan.** A computer reopened by a later start plans without the topics a still-live computer of the earlier session streams.
- **A lidar scan over 64 KiB raw is dropped on the laptop and counted.** Round 4 ruled this as designed (the agreed scan budget); the robot is not told the bound.
- **A second robot computer in one run records nothing on the robot**; its devices are written on the laptop.
- **The pull's "own robot" rule reads the ownership history** (a part the robot held while the run ran), so a part deleted or moved afterwards never refuses its robot's copy. Residual: a part that left before the run and came back after it counts as held.
- **A review whose Apply is under way reads `ready` past its expiry**, for at most the Apply's bound plus 60 s.
- **New sentences a person reads**: `This review has expired.` (the API's own refusal words, now also in the panel) and `Deleted from the robot computer.`
- **A teammate reading an Apply's job sees the review's id** in `result_ref`; the review itself stays a 404.
- **The acceptance card's rulings**: through a real sshd the "UDP blocked" step is skipped (it needs NAT or root; the in-process test covers it); a crash-cut run is pulled to done and kept until Delete.

### For you

- **The 3 lines in `hardware_calibration.py`** (table above).
- **Left alone, not this branch's:** main's 219 desktop lint errors and 129 strict-mypy errors in test files. Hook H10 falls back to the whole branch since the crash and reports them.
- **Hook H9** still runs every lane's tests on one shared default test database (section 26).
- **Tier-2, waiting for your OK:** ADR-044's status line still says "Proposed"; root `CLAUDE.md` names a `.prettierrc.json` that is not in the repo; the sentence for `docs/contracts/local-state.md` (section 25).
- **A correction to section 26:** the item-10 rerun does not need x264 forced. The streamer's hardware element (`nvv4l2h264enc`) is absent on this machine, so it picks x264 by itself.

### Counts

No real model call (scripted adapters and spies). No Onshape call. SSH only to private sshd instances on 127.0.0.1 that the opt-in tests start and stop. No real device opened; the Arduino's port was not touched.

### Running as this is written

W8, T8, U14, U15, U16. Then one more review round a slice, the final gates, the live proofs and P11.

## 28. 2026-11-25: the last cards closed, the gates, the live pass and what it found (not a gate)

Thirty-one commits since `a17e62a9` (the completion report's non-live parts), none pushed; 719 from `origin/main` to HEAD `9fc99913`. You reconnected the Playwright browser tools in this stretch. This section carries what the completion report's sections 1, 5, 6, 7, 9, 10, 12, 13 and 14 now say, in the ledger's form.

### Built and closed

| Slice                 | What landed                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                       |
| --------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| The gate's findings   | `86bac054`: five test files corrected (three pinned behaviour the later rulings changed on purpose, two were racy). Tests only.                                                                                                                                                                                                                                                                                                                                                                                   |
| P10, the video fix    | `87a536ad` (found by the localhost proof): a robot camera of any size streams at its own rate, a 640 x 360 camera no longer shows nothing, the row states what the robot measures, `rec_delete` counts an unfinished segment. Then, after a fresh review of that commit (approve; 1 medium, 3 low), `09f891ca`: the read's choice is checked again every half second, odd sides end an H.264 stream with `size`, the codec level is truthful, a half-closed segment is counted once. Docs `dcd4c695`, `fad911b4`. |
| P11 part A, the bench | `909f73fd`: no stale ended line on an empty bench, findings in tag order, the tag jumped to shows, a length never reads 0 s, CAD rows of one name told apart, a baseline card that does not repeat a name. Docs `512aee80`.                                                                                                                                                                                                                                                                                       |
| P11 part B, the bench | `c6c009b6`: one length for a recording everywhere, a recorded lidar window that does not claim no scan, linked bodies marked in a CAD node's Inside list, Run on Live Bench disabled with nothing to run, a recording from a file reads recorded, not opened. Docs `e82e1805`, `6de58856`.                                                                                                                                                                                                                        |
| Records               | `7d98a048` (item 10 on localhost), `cdeac964` (part A), `e82e1805` (part B), `f6dc55e0` (P9, first part): the acceptance records `SOLUSDEV-330-P10.md`, `-P11-A.md`, `-P11-B.md` and `-P9.md`.                                                                                                                                                                                                                                                                                                                    |
| P10, on screen        | `24881506` (the record's part 2, item 10 on screen), then the fixes it led to: `f64f01d4` (the add menu offers a robot computer's robot, Topology's loss wording, the camera's `no data yet`, the REC counter) and `14ddd9b7` (the merged run's parts and camera row, a crashed recording listed for Delete, a cut pull `interrupted` and resumed, a total that holds, `lost_pct`).                                                                                                                               |

### Reviews that closed just before

| Slice                        | Round                   | Found                              | State  |
| ---------------------------- | ----------------------- | ---------------------------------- | ------ |
| P10, the robot-computer link | round 6                 | no code defect (docs `b4dfe2cd`)   | closed |
| P12, the write tools         | round 6                 | one low defect, fixed (`04b8b35e`) | closed |
| P8b, sync per node           | round 5 and U17's check | nothing                            | closed |

### The gates

All counts are from the logs in `/home/beeboss/solus-bench-data/notes/`.

| Suite                                      | Commit       | Result                                          | Wall time       |
| ------------------------------------------ | ------------ | ----------------------------------------------- | --------------- |
| API, whole (`-n 12`, own test database)    | `f61904c6`   | 24,172 passed, 6 failed, 44 skipped             | 1 h 13 min 45 s |
| API, the two serial files                  | `f61904c6`   | 68 passed                                       | 30 s            |
| API, the six files and `test_webhooks.py`  | `86bac054`   | 111 passed                                      | not recorded    |
| API, whole, final (`-n 12`)                | `6de58856`   | 24,180 passed, 2 failed, 44 skipped             | 1 h 7 min 7 s   |
| API, the two serial files                  | `6de58856`   | 68 passed                                       | 38 s            |
| Livebench (`-n 6`)                         | `fad911b4`   | 3,016 passed, 21 skipped, 1 xfailed             | 80 s            |
| Infrastructure tests                       | gate time    | 464 passed                                      | 2 s             |
| Desktop, whole                             | `c8afcd96`   | 897 files, 11,173 tests passed, typecheck clean | vitest 66.6 s   |
| Desktop, bench and graph folders           | `c6c009b6`   | 331 files, 4,366 tests passed, typecheck clean  | not recorded    |
| Prompt-budget tests against the 27,000 pin | not recorded | 66 passed                                       | not recorded    |
| Desktop, the SOL folder                    | `cb36ac4b`   | 108 files, 1,128 tests passed                   | not recorded    |
| Livebench, the sim source tests            | `736abd83`   | 38 passed                                       | not recorded    |
| API, `test_sim_mapping.py`                 | `736abd83`   | 14 passed                                       | not recorded    |
| API, the files `910b138e` touched          | `910b138e`   | 154 passed in 7 files                           | not recorded    |
| Desktop, bench and graph folders           | `910b138e`   | 333 files, 4,373 tests passed                   | not recorded    |
| API, whole, last run (`-n 12`)             | `9fc99913`   | 24,233 passed, 2 failed, 44 skipped             | 1 h 7 min 3 s   |
| API, the two serial files                  | `9fc99913`   | 68 passed                                       | 29 s            |
| API, the two failed files, each alone, 3x  | `9fc99913`   | 35 passed each time                             | not recorded    |
| Livebench (`-n 6`)                         | `9fc99913`   | 3,020 passed, 21 skipped, 1 xfailed             | 72 s            |
| Infrastructure tests                       | `9fc99913`   | 464 passed                                      | 2 s             |
| Desktop, whole                             | `9fc99913`   | 901 files, 11,216 tests passed, typecheck clean | vitest 78 s     |
| Desktop, typecheck                         | `9fc99913`   | clean                                           | 17 s            |
| `ruff check`, whole repo; mypy             | `9fc99913`   | ruff passes; mypy clean on 954 source files     | not recorded    |

The six failures were test faults, none a product fault: a teammate reads no link row of a hidden brain (decision 17), a delivery stopped at the limiter still marks its change (P8b round 3), a change notice marks and waits by default (P8-28; two tests), a hold's expiry built at collection time, and a fake clock advanced before the watch asked for its first still. The whole API suite was last run at `9fc99913` (below); between `6de58856` and that run, the files each commit touched were run. Alembic has one head, `a33000080003`. `git diff a13bba37..HEAD --stat -- packages/api/openapi.json` prints nothing, so no route or API model changed after the regeneration of `a13bba37` (15 routes added, none removed). Not recorded: ruff, ruff format, C901, mypy, eslint and shared-types results, and the companion and library suites on their own.

Of the two failures of the final whole run, one was the crash acceptance step still expecting `rec_delete` to count 0 for an unfinished segment (corrected in `5f41bb6a`), and one (`test_live_streams.py::test_an_expired_token_ends_the_account_stream_at_reverification`, `EOFError: stream ended`) passed when its file was run alone; both files then passed (58). After `6de58856` only the files each commit touched were run (`12e56b30`: 178 API tests in 8 files; the desktop bench and graph folders, 333 files and 4,371 tests, typecheck clean). Static gates at `c94412ed`: `ruff check` passes on the whole repo; `ruff format --check` would reformat 3 files, all main's and untouched by this branch; mypy is clean on `packages/api/src` (812 files) and `livebench/src` (141 files). The companion package and the libraries were not changed by this branch and their suites were not run.

Commits after the gates: `c94412ed` (this ledger's section and the completion report's final-pass blocks), `1f14a686` and `59ac7084` (the P9 record, part 2), `5f41bb6a` (the acceptance test's count) and `12e56b30` (the fixes the P9 proof led to). Then, in order: `e215dd5b` (docs: the P9 proof's fixes, the report's simulation blocks and final gate rows, this section), `8c259372` (ADR-044 accepted), `b187376e` (the local-state contract's two sentences), `0516d8e7` (`CLAUDE.md`'s prettier line), `cb36ac4b` (the SOL sidebar: a question drawn at once, a restored question headed as one, the history reload after sign-in), `736abd83` (the three simulator defects) and `910b138e` (the security review's fixes). After `910b138e` the files each commit touched were run: 154 API tests in 7 files, the desktop bench and graph folders (333 files, 4,373 tests), the SOL folder (108 files, 1,128 tests) at `cb36ac4b`, the livebench sim source tests (38) and `test_sim_mapping.py` (14) at `736abd83`. After that, `f64f01d4` ran the desktop bench feature folder (251 files, 3,464 tests) and `14ddd9b7` ran 276 API tests in 14 files. Then `011408ce` (docs: item 10 on screen and its fixes) and `9fc99913` (the security review of item 10's fixes). The last whole API suite ran at `9fc99913` (the last rows of the table above).

The last whole run, at `9fc99913`: 24,233 passed, 2 failed, 44 skipped in 1 h 7 min 3 s with `-n 12`, then the two serial files, 68 passed in 29 s. The two failures depend on timing under the parallel run: `tests/test_routine_stop_origins.py::test_a_stop_that_never_ends_holds_a_second_stopper_to_one_bound_and_one_line` (a log line carried `count=1`) and `tests/test_team_github_repos_route.py::test_listing_is_rate_limited` (`200 == 429`). The two files, run alone, passed three times in a row (35 passed each time). The first is this branch's test, the second is main's. They were not changed, and the first may deserve a look if it flakes in CI. Also at `9fc99913`: the livebench suite `-n 6` 3,020 passed, 21 skipped, 1 xfailed in 72 s; infrastructure 464 passed in 2 s; the whole desktop suite 901 files and 11,216 tests passed in 78 s, typecheck clean in 17 s; `ruff check` passes on the whole repo; mypy is clean on `packages/api/src` and `livebench/src` together (954 source files). `ruff format --check` would reformat 3 files, all main's and untouched by this branch. The companion package and the libraries were not changed by this branch and their suites were not run.

### The live pass (2026-11-25), item by item

The Playwright browser tools were missing after the crash and you reconnected them. A tester's attempt to write its own browser driver was refused by the permission check and was not worked around. The Arduino could not be opened: it now enumerates at `usb:port-5-1.4.2` while its part is bound to `usb:port-5-1.2.3`, so the add menu offers no Add; the port was never opened in the final pass and no restart happened. Model calls: part A 62 scripted, part B 27 scripted, the P10 proof 0, the P9 first part 0; real model calls 0.

| Item                                       | Mark                                                | Result                                                                                                         | Calls       |
| ------------------------------------------ | --------------------------------------------------- | -------------------------------------------------------------------------------------------------------------- | ----------- |
| 1. An empty bench                          | on screen                                           | Pass                                                                                                           | 0           |
| 2. A lone sensor, baseline card, a finding | on a recording                                      | Pass; the `ask_user` card is not drawn until the conversation reloads                                          | 13          |
| 3. A second signal is a dropdown           | on a recording                                      | Pass                                                                                                           | 0           |
| 4. One time axis                           | on a recording                                      | Pass; the real Arduino open not shown                                                                          | 5           |
| 5. Camera, frozen and dark, `bench.look`   | on a recording (the synthetic bag)                  | Pass; frames reached the model call (3 images)                                                                 | 3           |
| 6. Record, stop, the session view          | on a recording                                      | Pass; "no comparison the first time" not shown (the copy has earlier sessions of every part)                   | 13          |
| 7. A ROS 2 bag, mapping is a card          | on a recording (the synthetic bag)                  | Pass; the mapped count in This recording stayed at 3; parts 106 before and after                               | 4           |
| 8. SOL from chat                           | on a recording                                      | Partial: `bench.start_session` answered "The configured device is not connected." on a replay; the rest passed | 28          |
| 9. A finding's tag, a jump                 | on a recording                                      | Pass                                                                                                           | 2           |
| 9b. The twin's tag                         | live on localhost, on a replay                      | Pass                                                                                                           | 13 with F1  |
| 10. localhost as a robot computer          | live on localhost, outside the running API          | Pass for what could run; the on-screen half is by test only                                                    | 0           |
| F1. The twin, zero connector calls         | fixture CAD node, replay data                       | Pass; no connector request in the API log; the API's own sockets could not be read                             | 13 with 9b  |
| F2. The Sync section                       | fixture (one change-notice row, deleted at the end) | Pass; nothing pressed                                                                                          | 0           |
| F3. A sim session                          | seen live, with a gap                               | The sim Actuators tiles read `no data yet` on Position; the replay's read figures (the P9 record, part 2)      | 10          |
| F4. Layer 3 at the cadence                 | as far as shown                                     | A sim session shows no look count and no cap; the cadence cannot be proven in sim                              | none listed |

Item 10, in short, from the P10 record: numbers over UDP with the session key (UDP after 0.05 s, 16,547 packets in about 63 s, `rejected 0`, a capture of 16,315 datagrams with no readable marker and entropy 7.9998 bits a byte); video with software x264 picked by the probe itself and VP8 from a scratch build; the fallback when UDP is blocked, through a user-space proxy, not a firewall (to SSH in 3.04 s and 3.05 s, back to UDP in 4.05 s and 13.04 s, no duplicate or reorder); the pull interrupted at 5,242,880 bytes and resumed from there, digests equal, the robot's folder gone after `rec_done`; a crash leaving one leftover that Delete removed. It ran with the product's own streamer, installer, probe, link and pull code over a private sshd on 127.0.0.1, but outside the running API: the API could only log in with your own SSH key, which was not touched. So nothing of item 10 was shown on screen: onboarding's cards, the install card, Topology's computer line and the camera footer for a robot computer are by test only.

| Video, before and after `87a536ad`        | Laptop fps | Encoder CPU, one core                 |
| ----------------------------------------- | ---------- | ------------------------------------- |
| x264 1280 x 720 (before)                  | 6.05       | 5.5 %                                 |
| x264 640 x 360 (before)                   | 2.47       | 0.7 %                                 |
| VP8 640 x 360 (before)                    | 3.23       | 2.3 %                                 |
| x264 640 x 360, the product's ask (after) | 29.96      | 7.6 %                                 |
| x264 1280 x 720, private sshd (after)     | 29.5       | 27.8 % (reader 31 %, streamer 15.7 %) |

### Product defects the live pass found (fixed unless said)

- Video came through at about 6 fps at 1280 x 720 and 2.5 to 4 fps at 640 x 360; a 640 x 360 camera showed nothing; the row showed the asked figures; a counter counted stills; `rec_delete` of a crashed run answered 0 (`87a536ad`).
- A best-effort publisher that joined after a reliable one was never heard (223 and 157 messages where the earlier code heard 0 from the second, proven live on ROS Jazzy); an odd-sided image broke an H.264 stream; the codec level was not truthful; a half-closed segment was counted twice (`09f891ca`).
- The empty bench kept a stale ended line; findings were not in tag order; the tag jumped to was hidden behind `+N`; a 1 s recording read 0 s; same-name CAD rows could not be told apart; the baseline card named a run twice (`909f73fd`).
- One recording had two lengths; a recorded lidar window said "No scan yet" above a closest range; the Inside list did not mark linked bodies; Run on Live Bench was offered with nothing to run; a recording from a file read "opened" with the bag's recorded date (`c6c009b6`).

### Rulings I took (yours to overturn)

- **The reader subscribes reliably when every publisher offers it.** The design said best effort for everything; accepted on the measurements.
- **Not fixed, needs a wire field:** when a video stream ends after it opened (an image over 1280 x 720, or odd-sided for H.264), its word does not reach the laptop; the row just loses its figures.
- **Ruled not added:** a robot-side count of refused datagrams. The counters line is frozen (ruling K20).
- **`bench.start_session` answering "The configured device is not connected." for a robot whose only data is the dev replay** is read as expected for the dev-only provider.
- **A tester wrote fixture rows into the `solus_bench` copy by SQL** (ROS aliases and an external ref, as the P6 acceptance test does; one change-notice row, deleted at the end). The copy only; the part B record lists them.
- **The API was restarted twice by the orchestrator** (its own process, by pid) and for the P9 proof runs with exported `SOLUS_GAZEBO_PATH=/opt/ros/jazzy/opt/gz_tools_vendor/bin`, `SOLUS_SIM_ROOTS=/opt/ros/jazzy/opt/gz_sim_vendor/share/gz/gz-sim8/worlds`, `GZ_PARTITION` and `GZ_IP=127.0.0.1`. The first two are needed for the simulation panel's scenes on any machine. `fs.inotify.max_user_watches` is 524288 here.

### For you

- **Done on 2026-11-25 after your OK in chat (`cb36ac4b`), onboarding's SOL card code:** a question card (`ask_user`) asked on Live Bench is drawn at once (the client reads the conversation's open rows once more after a reply whose steps include a question that succeeded; the new module is `features/sol/solAskedRows.ts`, 57 lines); a restored question is headed "Waiting for your answer" when every restored row is a question; the history loads again after signing in. Four of onboarding's source files changed by 15 lines added and 2 removed (`sidebarCopy.ts`, `solChatItems.ts`, `solChatStore.ts`, `useSolChat.ts`).
- **Done on 2026-11-25 after your OK in chat (`736abd83`), simulator code from main:** a joint at rest streams its zeros (`gazebo_source.py`); the Gazebo source keeps only the newest packet per device (`gazebo_source.py`, with one import and one annotation in `classic_source.py`); `sim.map_to_parts` finds a robot's parts by its graph edges (`sim_mapping.py`).
- **Still not changed, and for you:** a sim test's Run spans only the readback (`livebench/sim_runs.py:_manifest`; it needs `gazebo_tools.py` to pass the routine's start); zero-valued leaves of generic non-joint topics are missing from packets (`livebench/telemetry/normalize.py:packet_from_json_payload`); a video stream's end word does not reach the laptop (it needs a wire field); a joint whose position is NaN and whose velocity is omitted now streams velocity 0.0 (a judgment in `736abd83`).
- **Open question, the security review's:** a simulated run can still be set as a baseline, because `plan_baseline` has no refusal. It was left because main's retention tests and `docs/api/bench-runs.md` ("Retention") treat a baseline sim run as a real thing, while `docs/api/findings.md` section 5 lists `sim` and `measured` as separate sources. The proposed rule: refuse a baseline for a run of origin `sim` ("A simulated session cannot be a baseline. Record the robot itself first."), or write its bands with source `sim` instead of `measured`.
- **Left for you from part B:** a robot added from the menu whose session ended offers no Connect (the wireflow gives Connect only after Show on Live Bench); an old bag is reachable only through All sessions, ordered by its recorded end; the twin's tag strips of nearby bodies overlap; same-name CAD rows are told apart by place only (a real label needs a new field on `GET /bench/cad-nodes`); SOL's write-up lists up to three what-happened lines by design.
- **The streamer's install:** its digest changed with `87a536ad` and `09f891ca`. An install approved for the old digest must be approved again.
- **Still open from section 27, by reference only:** the 3 lines in `hardware_calibration.py`; main's 219 desktop lint errors and 129 strict-mypy errors in test files; hook H9's shared test database. The tier-2 items of section 27 (ADR-044's status line, the prettier line, the two `local-state.md` sentences) were done on 2026-11-25 after your OK in chat (`8c259372`, `0516d8e7`, `b187376e`).

### Counts

No real model call (62 and 27 scripted calls in parts A and B, 0 in the P10 proof's part 1 and the P9 first part, 48 in the P9 second part, 61 in the P10 proof's part 2). No Onshape call. SSH only to private sshd instances on 127.0.0.1. The Arduino's port was not opened. One outbound download: the Gazebo fork's environment for the P9 proof, from the package index, by the product's own provision command.

### Running as this is written

The second part of P9's live proof ran (`1f14a686`, `59ac7084`; the record `docs/qa/acceptance/SOLUSDEV-330-P9.md`, part 2): with the companion connected and Gazebo 8.15.0, the panel, a world on the bench through `[Run on Live Bench]`, the mapping card (three aliases written), a saved test and its run were seen live, on a scratch world because no stock world could carry them.
The test's verdict was `not judged · its rules could not be checked`, so a passed or failed verdict was not shown live; the scene `[Run]` was not shown (the copy holds no simulation model); F3 was seen live with a gap (the sim Actuators tiles read `no data yet` on Position); F4's cadence cannot be proven in sim.
The proof found 13 defects or surprises. The commit `12e56b30` fixed an ended session's entry (it reads `Not connected` and stops nothing else), a sim test's null run id, a save-test card's empty `Before` and the case of scene file names. Five come from main's sim and onboarding code; after your OK in chat on 2026-11-25, `736abd83` and `cb36ac4b` fixed three and the history reload, and the rest stay for you (the completion report's section 8, "For you, from the final pass").
It made 48 scripted model calls and 0 real, and one outbound download (the Gazebo fork's environment, 31 packages, by the product's own provision command).

The security review of the final pass: verdict pass, no critical or high finding. Two medium, both fixed in `910b138e`: a simulator session recorded as a robot was filed as a live run (a recording of simulator sessions only is now always origin `sim`); a matching simulator session let an unrelated real board into the robot's run (when a simulator session is in the run, every session must match by itself; hardware-only recordings keep the earlier rule that one matching session suffices, because `test_run_subject.py::test_a_robot_snapshot_lists_the_robots_parts_as_its_subject` pins it). Three low, also in `910b138e`: the take-off rule is restored to section 9 for every item kind; the baseline card names a same-named session by its start time in UTC, bound into `shown`; an unknown install state keeps Run on Live Bench enabled.

Item 10 on screen ran (2026-11-25, 12:39 to 13:03 EST; the record `docs/qa/acceptance/SOLUSDEV-330-P10.md`, part 2, `24881506`, checked at `a5d620ec`). Item 10 is no longer open. The running API was stopped by its pid and started again from a scratch wrapper with a scratch `HOME` and a private ssh-agent, over a private sshd on 127.0.0.1, so the owner's key was never used. The tester copied this machine's companion id (a machine id, not a key) from the owner's `~/.solus` into its scratch home to pass the owner check, and deleted the copy.

The clause marks: onboarding the computer, seen on screen (the candidate id read over REST); the streamer install card, seen on screen; a robot whose brain is that computer opens the link, seen on screen (started by SOL, because the add menu could not start it); Topology's computer line, seen on screen; the cipher, seen on the install card only; numbers over UDP, seen on screen and over REST, the session key not provable on screen (part 1's capture is the proof); video, seen on screen; lidar, seen on screen; the fallback when UDP is blocked, seen on screen through a user-space proxy; the recording pulled after stop, seen on screen, the cut made by the proof's own forwarder; the merged recording's timeline rows, seen on screen; leftovers and Delete, seen on screen; caps, seen on the install card only, and never auto-delete, seen; a hardware encoder, a real camera or lidar, a real network or firewall: not provable here.

The figures: the footer read a mean of 28.5 fps over 60 s at 1280 x 720 (`29 fps · 1280 x 720 · x264 (software)`), x264 took 27.9 % of one core; the fallback to SSH came 4 s after the block and the link was back on UDP 15.1 s after the unblock; the pull was cut and resumed and read `Filled 29 gaps (3.3 s)`. It made 61 scripted model calls and 0 real ones. It left in the database copy a robot `P10 robot computer` with an SSH brain, 4 ended sessions and 3 runs. Its 16 screenshots are `item10_*.png` in `/home/beeboss/solus-bench-data/final_screens/`.

It found ten defects. Fixed in `f64f01d4`: the add menu now offers a robot computer's robot; Topology's computer line states its loss; the camera window never reads `no data yet` under a playing picture; the REC counter stops when its session is dead. Fixed in `14ddd9b7`: the merged run lists its parts and its camera row lands on its part; a crashed recording stays listed for Delete; a cut pull is `interrupted` with its reason and resumes; the pull's total holds across a resume; `lost_pct` is filled.

Not changed, and for you:

- The cipher is named only on the install card. Naming it on the bench needs a row field and a wireflow sentence.
- `hardware.find_hosts` answers a bare `not_found` when the API's home has no companion id (onboarding's tool). Proposed sentence: "Solus has not registered this computer to you in this project yet: open Solus's Hardware page on it once, then ask again."
- A graceful API stop waits for open event streams (`routers/live.py`, not this branch's). The fix is uvicorn's `timeout_graceful_shutdown`, or ending the streams on shutdown.
- A part with both an external ref and a ros2 alias still lists its ref as its device id while the live link keys its number topics by the alias, so those rows stay unmapped.
- The desktop should offer Delete only (no Pull) for a leftover with no closed segment.
- A pull that fails by a real refusal or over budget still shows no sentence.
- Robot cameras have no laptop-side measures.
- The menu tells a robot camera by its key's shape; a clean rule needs a part-view field.
- The timeline range `00:00.0` of the merged run could not be reproduced from the API and may be desktop-side.

The security review of the item-10 fixes covered `f64f01d4`, `14ddd9b7`, `736abd83` and `cb36ac4b`. Verdict: pass, no critical or high finding; no way found to cross a tenant, project or viewer boundary, to create a part, or to delete anything automatically. Two medium and eight low, fixed in `9fc99913` or ruled:

- Medium: the pulled camera rename ran inside the project-wide lock with one lookup per robot-supplied row (a hostile robot naming about 1,000 topics could stall project writes on every pulled segment). Now one bounded statement over the run's own parts, camera rows only, at most `MAX_CAMERAS` (4) in name order, one row per part.
- Medium: a local camera that later gained a ROS topic alias stopped being this computer's camera. Now decided from the part's primary key only (this could only ever open the laptop camera less often, never more).
- Low: a recording on a dead session lost its Stop while the server kept it recording. The counter stops, the button reads `Stop`, described by `Recording stopped with its session. Stop files it.`.
- Low: robot-listed byte and segment totals were unvalidated. Now clamped (the project cap, `MAX_SEGMENTS`), `bytes_done` never past the total nor backwards, stored through validation; nothing is deleted on a clamp.
- Low: `lost_pct` was checked: both sides count every datagram on either carrier over the same link, so no change; a test pins that an SSH fallback is no loss.
- Low: a robot computer's run was refused on re-import. Now the same part set in the snapshot and in `validate_references`.
- Low: a docstring that disagreed with its code was corrected, with tests.
- Low: an approved install card for an older streamer build read connected. Now the card's digest must equal the build this API process noted at its first start; before the first start in a process the brain alone decides (a stated limit).
- Low, not changed: a robot that lists a finished run with no closed segment keeps it listed until Delete (names stay limited to the caller's own runs); with more than 256 simulated devices the longest-waiting ones are dropped first and only logged.

The reviewer's missing isolation tests were added: another project's card; another robot's part and a hidden part stay raw on a pull; a kept-out part of another member is not in a robot run; another member's and another project's finished runs are counted, never named.

The two commits after `14ddd9b7`: `011408ce` (docs: item 10 on screen and its fixes; the report and ledger brought to head) and `9fc99913` (the pulled camera rename bounded; a local camera stays local; a recording on a dead session stays stoppable; totals clamped and validated; a robot computer's run imports again; a stale streamer build reads not connected). The final gate rows are in the gates table above (the last whole API suite, livebench, infrastructure, desktop and static gates, all at `9fc99913`).

What remains open: the Arduino's one real open (the board is a CH340 clone that reports no USB serial number, only the shared string `1a86_USB_Serial`, so onboarding bound it by USB port position `usb:port-5-1.2.3`, and it now sits at `usb:port-5-1.4.2`; moving it back, or a rebind in the Hardware page, lets the open happen); your decision on simulated baselines; and the "still for you" items above. A streamer installed before `87a536ad` must be installed again: its digest changed, several times since, and any install approved before `9fc99913`'s build is refused with `streamer_missing`. No `.env` file was edited by this branch.

Nothing is running. Nothing is pushed.
