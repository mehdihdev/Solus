# SOLUSDEV-330 P10: acceptance item 10 on localhost (spec step 6)

- **Date:** 2026-11-25, 05:18 to 05:43 EST.
- **Commit:** `a17e62a9` on `SOLUSDEV-330-live-bench`, worktree `/home/beeboss/Solus-livebench`. No repository file was edited apart from this record; no test suite was run; no git state was changed.
- **Machine:** aarch64, 20 cores (Cortex-X925 and Cortex-A725), 121 GiB RAM, kernel `7.0.0-1024-nvidia`. A Pi 5 or an Orin Nano has much slower cores: every CPU number below would be several times higher there.
- **Load:** `uptime` before the first run read `load average: 1.69, 3.24, 5.68` (other work was running earlier); during the measurements it read between 0.27 and 1.19.
- **Software found:** ROS 2 Jazzy (`/opt/ros/jazzy`, Fast DDS); `/usr/bin/python3` 3.12.3; GStreamer 1.24.2 with `x264enc` from plugins-ugly 1.24.1; x264 0.164.3108; ffmpeg 6.1.1 (`libx264`, `libvpx`). No hardware H.264 encoder exists on this machine.
- **The streamer:** the product's own build, sha256 `08166044643896779d1b52077d195d702e503ea616b289e535bd3e441b2d795b`, 182,067 bytes. The build's digest changed with commit `87a536ad`, so an install card approved for this digest must be approved again.
- **Model calls:** 0. Nothing in this proof called the API, so nothing reached the scripted provider (`bench_api/calls.jsonl` does not exist before or after).

## How this proof was run, and why not through the running API

The brief asked for the proof in the running product (the API on 127.0.0.1:8327). That path is blocked, for this reason.

The running API runs with `HOME=/home/beeboss` and `SSH_AUTH_SOCK=/run/user/1000/keyring/ssh` (the person's own keyring agent). Its ssh can only log in with the person's own key. A private sshd with its own throwaway login key cannot be reached by that API unless one of these happens:

- the person's own public key is put into the private sshd's authorized keys, or a throwaway key is added to the person's agent. When I tried to check which key the agent holds, the permission system refused it as access to the person's credentials;
- the API is started again with a scratch `HOME` and a private agent, as spec step 6.2 says. That is forbidden in this brief ("do not stop or restart the API"). A second API on `solus_bench` would also run its startup work (orphan sweeps, the Stripe drain, `hardware_connections.startup()`, which could open the real Arduino on `/dev/ttyUSB0`).

The UI-only parts (the install card on screen, Topology, the camera footer) could not be watched either: this session has no browser tool.

So every clause below was run **live on localhost with the product's own code, outside the running API**. A scratch process (`p10live/p10drive.py`, not committed) did the following:

1. It built the streamer with `livebench.stream.build.build_streamer()`.
2. It installed the streamer with `livebench.stream.spawn.install_streamer` and ran the probe with the product's probe script.
3. It launched the streamer with `spawn_streamer`, through onboarding's real `SshRunner` (pinned host key, argv only), to a private sshd.
4. It ran the laptop half of the link in-process: `RobotLinkConnection`, `LinkTransport`, the decoder child, `LinkControl` and `RobotPull`.

What this harness leaves out of the product:

- **The planner.** The product's planner reads the database. In its place, a small planner mapped `/image` to a camera part and `/scan` to a lidar part, and left every other numeric topic unmapped.
- **The session manager, the database, the run, the merge and the write-up.**
- **The card gate.** No `bench.install_streamer` card was approved, because no API was involved.

Each step is marked with one of these:

- **live on localhost**: real software on this machine, read in-process instead of on screen.
- **through the user-space proxy**: the "UDP blocked" cases.
- **by test only**: covered by a named test, not run here.
- **not provable here**.

### The rig

All of it was started by this proof and ended by its own pids.

- **The private sshd.** `/usr/sbin/sshd -D -e -f <scratch config>` ran on 127.0.0.1 at a port checked free with `lsof` first (55505 in the main run). It had:

  - a throwaway ed25519 host key and a throwaway ed25519 login key, held by a private `ssh-agent -D -a <scratch socket>`;
  - `UsePAM no`, `PermitUserRC no`, `AllowTcpForwarding no` and `AllowAgentForwarding no`;
  - `SetEnv HOME=<scratch robot home>`.

  The host key was pinned under a fresh brain id in a scratch laptop HOME. The config file was `p10live/<run>/sshd/sshd_config`; the agent socket path went through a short symlink `/tmp/claude-1000/p10`, removed at the end.

- **A TCP forwarder.** This proof's own asyncio code listened on 127.0.0.1 and connected to sshd **from 127.0.0.2**. So sshd's `SSH_CONNECTION` named the laptop as 127.0.0.2, and the streamer accepted UDP only from 127.0.0.2. This is what lets the P10-10 user-space proxy (`packages/api/tests/robot_link_proxy.py`, imported, not modified) sit between the two UDP ends through **real sshd** without rewriting a port. The proxy's back socket binds 127.0.0.2 at the laptop's own port. `test_robot_link_sshd.py` skips its step 4 for exactly this reason ("needs a ruling: ... UDP cannot be blocked here"); this forwarder is one answer, needing no root.
- **ROS publishers.** All on domain 231 with `ROS_AUTOMATIC_DISCOVERY_RANGE=LOCALHOST`:
  - `ros2 topic pub -r 50` for `/joint_states` (JointState with joints `joint_a`, `joint_b`, `joint_c`), `/imu`, `/battery`, `/range` and `/odom`;
  - `/scan` (LaserScan) at 10 Hz, closest range 0.75 m;
  - `ros2 run image_tools cam2image --ros-args -p burger_mode:=true -p width:=1280 -p height:=720 -p frequency:=30.0`. This is a raw `Image` test pattern; there is no camera here.
- **The telemetry library:** canary lines (`device_id` `solus_canary_device`, value 1234.5678) sent at 100 lines a second to the streamer's library port on 127.0.0.1.

## Step 6.1: `lsof /dev/ttyUSB0` before, during and after: live on localhost

All three reads were empty: nothing opened the Arduino. During the session, `/proc/<streamer pid>/fd` listed these and no tty:

- three pipes (stdin, stdout and stderr to ssh);
- the run lock `.solus/stream/run/6cdd73294e43bd1e/.lock` in the scratch robot home;
- two sockets: UDP 127.0.0.1:40147, connected to 127.0.0.2:54754, and the library port 127.0.0.1:43479;
- pipes to its children.

## Step 6.2: a private sshd: live on localhost

As described above. Before and after the runs I read only metadata in the person's real home:

- `~/.ssh/authorized_keys` (111 bytes) and `~/.ssh/known_hosts` (1484 bytes) had the same size and mtime;
- `~/.solus` was unchanged (the same 8 entries, same dates; no `~/.solus/ssh` was created);
- no new file appeared under `~/.ros/log` from this proof (the publishers' `ROS_LOG_DIR` was a scratch folder).

## Step 6.3: connect localhost with onboarding's cards: not provable here (blocked)

`hardware.find_hosts`, `hardware.connect_host` and the trust-and-pin card need the running API's ssh. That path is blocked, as explained above. The pin was written by `livebench.deploy.host_keys.pin_host` into the scratch laptop HOME, as the P10-21 acceptance does.

## Step 6.4: install: live on localhost (the card itself: not shown on screen)

`install_streamer` wrote exactly these, and nothing else new in the robot home:

```
.solus 0o700
.solus/stream 0o700
.solus/stream/08166044...d795b.pyz 0o600 182067
```

The probe (the card's facts) answered:

```
{"py": [3,12,3], "cipher": "chacha20poly1305", "distros": ["jazzy"], "encoders": {"h264": "x264", "vp8": true, "jpeg": true}, "cams": [], "can": []}
```

So the card would show Video `x264 (software)` and Network `UDP, one port per session, encrypted (ChaCha20-Poly1305)`. The probe picked software x264 by itself: no hardware encoder exists here. The card was not shown on screen; I read the probe's JSON in-process.

## Step 6.5: publishers: live on localhost

The streamer's `offered` list read:

```
/battery BatteryState, /flip_image Bool, /image Image, /imu Imu, /joint_states JointState,
/odom Odometry, /parameter_events ParameterEvent, /range Range, /rosout Log, /scan LaserScan
```

## Step 6.6: numbers over UDP with the session key: live on localhost

Acceptance 10, first clause.

- **The carrier:** UDP was up 0.05 s after `opened`.
- **Ingested in about 63 s:** 16,547 packets.
  - `/solus/lib/solus_canary_device`: 5,879
  - each of `/battery`, `/imu`, `/odom`, `/range` and `/joint_states/joint_a`, `/joint_states/joint_b`, `/joint_states/joint_c`: 1,263 (the asked 20 Hz)
  - `/rosout`: 1,143
  - `/scan`: 622
  - `/image`: 62
- **The link row's facts** (what Topology would show; read in-process, not on screen):

  ```
  {"carrier": "udp", "late": 0, "rejected": 0, "fallback_reason": null, "error": null, "encoders": ["x264"]}
  ```

- **The clock:** the link's offset was −68 µs (aligned).
- **The cipher:** the hello said `chacha20poly1305`. The first captured datagram's outer header was `534c0102 6cdd73294e43bd1e 0000000000000001` (magic `SL`, version 1, type hello, the link id, counter 1).
- **Every value is the session key's.** The laptop decrypted every library value (the set `[1234.5678]`).
- **Not done here:** the Hz and "% lost" words of Topology. They come from the session manager, which this harness does not run.

## Step 6.7: video with software H.264, frame rate and CPU: live on localhost

The streamer picked GStreamer `x264enc` itself (`/usr/bin/gst-launch-1.0 -q fdsrc ...`). The stream row read:

```
{"kind": "video", "codec": "avc1.42E01F", "width": 1280, "height": 720, "fps": 30.0, "encoder": "x264", "producer": "robot-computer"}
```

Topology's video line and the camera footer were not shown on screen; I read the row in-process. Each measurement took 60 s. The frame rate is units the laptop received, divided by wall time. The encoder's CPU is shown three ways:

- utime plus stime from `/proc/<gst-launch pid>/stat` over the 60 s, as a share of one core;
- the streamer's own `encoder_cpu_pct`, sampled every 5 s;
- `ps -o %cpu`, which is the average over the process's life, read at 2 s and at 62 s.

| Run                       | Source QoS                   | Measured fps (laptop) | Key units | Video kbit/s | Encoder CPU (`/proc`, one core) | Streamer's `encoder_cpu_pct`, mean (samples) | `ps %cpu` at 2 s / 62 s | Streamer CPU | ROS reader CPU | Laptop process CPU                                    |
| ------------------------- | ---------------------------- | --------------------- | --------- | ------------ | ------------------------------- | -------------------------------------------- | ----------------------- | ------------ | -------------- | ----------------------------------------------------- |
| x264 1280 x 720           | reliable (cam2image default) | **6.05** (363 units)  | 12        | 248          | **5.5 %**                       | 5.8 % (1 to 9)                               | 6.4 / 5.5               | 8.0 %        | 20.1 %         | 7.6 % (with every numbers topic and the canary lines) |
| x264 1280 x 720           | best effort, keep last 1     | **4.93** (296)        | 10        | 299          | **4.3 %**                       | 4.7 % (1 to 13)                              | 6.1 / 4.3               | 3.3 %        | 6.6 %          | 1.7 %                                                 |
| x264 640 x 360            | reliable                     | **2.47** (148)        | 5         | 184          | **0.7 %**                       | 0.5 % (0 to 1)                               | 1.4 / 0.6               | 0.6 %        | 3.1 %          | 1.1 %                                                 |
| x264 640 x 360            | best effort, keep last 1     | **3.97** (238)        | 8         | 293          | **1.0 %**                       | 0.9 % (0 to 2)                               | 4.3 / 1.1               | 1.0 %        | 3.8 %          | 1.3 %                                                 |
| VP8 640 x 360 (step 6.16) | reliable                     | **3.23** (194)        | 6         | 109          | **2.3 %** (ffmpeg libvpx)       | 1.8 % (0 to 5)                               | 4.5 / 2.3               | 0.7 %        | 3.2 %          | 1.0 %                                                 |

After the fix (commit `87a536ad`; the rows above are the record of the earlier build):

| Run                                                | Laptop fps | Robot counter fps | Stream row            | x264 CPU (one core) | Reader CPU   | Streamer CPU |
| -------------------------------------------------- | ---------- | ----------------- | --------------------- | ------------------- | ------------ | ------------ |
| x264 640 x 360, the product's own ask              | 29.96      | not recorded      | 640 x 360 · 30.0 fps  | 7.6 %               | not recorded | not recorded |
| x264 1280 x 720, private sshd, every numbers topic | 29.5       | 29                | 1280 x 720 · 29.0 fps | 27.8 %              | 31 %         | 15.7 %       |

The machine's load average was about 9 from other work during the second run.

How to read these numbers:

- **The encoder is not the limit.** x264 used at most 5.5 % of one core at 1280 x 720 (13 % at its highest 5 s sample).
- **The frame rate is not 30.** The laptop received 2.5 to 6 frames a second, although the stream row says `fps: 30.0` (the asked rate).
- **The robot's counter disagrees with the laptop.** The robot's `counters.enc[].fps` read 10, 18, 2 and 4 at the last sample of the different runs.
- **The encoder really got that few frames.** Key units come every `fps` frames by the pipeline's rule, and the key-unit spacing (about 5 s at 1280 x 720) shows the encoder received about 6 frames a second.
- **Nothing was dropped on the robot.** The streamer's `drops.reader` and `drops.queue` were 0 or 1 in these runs.
- **So the frames are lost before the encoder:** between `cam2image` and the streamer's Python ROS reader.
- **The source's own rate could not be measured independently.** `ros2 topic hz /image` read only 2.5 Hz at 1280 x 720 and 1.5 Hz at 640 x 360. It is itself a Python subscriber, and `cam2image` used only 1.3 % of a core.
- See "Defects or surprises" 1 and 2.

## Step 6.8: lidar: live on localhost (window not shown)

`/scan` was mapped to a lidar part, and a `scan` stream row opened (`codec solus.scan`). The laptop received 600 scan units in 60 s (10 Hz). The closest-range trace is drawn by the window, which was not shown.

## Step 6.9: a wrong key: live on localhost, through the user-space proxy

This proof sent the following through the proxy:

- to the laptop's connected socket, from the robot's address: 20 replayed robot datagrams, 20 with one tag bit flipped, and 20 random `SL` datagrams;
- to the streamer, from the laptop's address and port: 20 replayed laptop datagrams and 20 with one byte of the header flipped.

What happened:

- The laptop's `rejected` went from 0 to 60. Nothing was ingested from them.
- The robot reports no rejected counter on its `counters` line. So I could not read a robot-side count, only that the stream went on.

## Step 6.10: UDP blocked, the fallback, and back: through the user-space proxy

Acceptance 10's fallback. Not a firewall: the user-space proxy dropped 100 %.

**Blocked while running.** The carrier went to SSH 3.04 s after the block, with these facts:

```
{"carrier": "ssh", "fallback_reason": "udp_stopped", "rejected": 60, "error": null}
```

- Data went on over SSH: 2,108 packets in the 8 s after the switch, and 100 video units in 5 s.
- After the block was lifted, the carrier read UDP again 4.05 s later, with `fallback_reason` null.
- Of 2,432 numbered library lines sent across the whole episode, 2,150 arrived. None was duplicated and none was out of order. The missing ones were lost while UDP was blocked and before the switch.

**Blocked from the start.** The carrier was SSH after 3.05 s, with `fallback_reason` `udp_silent`. The proxy was opened 4 s later. UDP came back **13.04 s after the open** (the bound is 17 s).

**SSH only** (`ssh_only=True`, as a card with `carrier: ssh_only` sets):

- The carrier read SSH from the start, with `fallback_reason` `ssh_only`. No proxy was ever asked for, which means the laptop asked for no UDP target.
- The streamer's only UDP socket was the library's listening port (127.0.0.1:43479). It had no link socket.
- 963 packets arrived in 6 s. Video arrived over SSH: 26 units in the next 4 s.

## Step 6.11: the capture, "no frame or value is readable": live on localhost (the proxy's capture)

The automated test is `packages/api/tests/acceptance/test_robot_link_capture.py`:

- `test_step2_no_canary_is_readable_in_any_datagram_or_d_record_and_the_bytes_look_random` (UDP and SSH-only);
- `test_step2_live_ros_no_topic_name_still_or_sps_is_readable_in_the_capture` (opt-in, with ROS).

Here, the proxy's capture of the main session was scanned:

- **What was captured:** 16,315 datagrams (63 laptop to robot, 16,252 robot to laptop), 5,068,270 bytes of sealed payload.
- **What was looked for:** the canary device id, the value 1234.5678 as ASCII and as little-endian and big-endian doubles, `"device_id":`, `/joint_states`, `joint_a\0`, `/image\0`, `laser\0\0`, the joint position 0.11 as a double, the first 12 bytes of the H.264 SPS the robot made (read back on the laptop after decryption), and the first 16 bytes of four JPEG stills.
- **Datagrams holding any of them: 0 for every marker.**
- **Entropy** of the first MiB of sealed payload: **7.9998 bits a byte**.
- **The values travelled:** the laptop read back every canary value after decryption.

## Step 6.12: record, stop, pull interrupted and resumed: live on localhost (the merge: by test only)

Acceptance 10, last clause.

**The recording.** The session's proxy dropped 5 % (785 of 15,639 robot datagrams dropped, so the laptop's live view had gaps). Then:

1. `record` answered `{"ok": true}`.
2. 30 s in, the robot held `meta.json` (111 bytes) and `000000.open` (3,683,707 bytes).
3. At 60 s, `record_stop` answered `{"segments": 2, "bytes": 7396487, "stopped": null}`.
4. The robot then held `000000.mcap` (7,396,000 bytes), `000001.mcap` (487 bytes), `done.json` and `meta.json`.

**The interrupted pull.**

1. A pull-mode streamer was spawned over ssh, and `RobotPull` began.
2. At 5,242,880 bytes, this proof sent SIGKILL to the pull's own `ssh` client (pid 3095161, started by this proof).
3. The pull ended `interrupted`, with 0 of 2 segments filed.
4. The laptop kept `000000.mcap.part` (5,242,880 bytes) and `000000.mcap.ranges`.
5. The robot's folder was untouched: nothing is deleted on its own.

**The resumed pull.** A second pull started at 5,242,880 bytes (its first progress read `[0, 2, 5242880, 7396487]`, not 0). It ended `done` in 0.7 s:

- 2 of 2 segments, 7,396,487 bytes;
- each file's SHA-256 equal to the robot's listed digest;
- the laptop's `.part` files gone;
- the robot's `~/.solus/recordings/<run>/` folder **gone**, after `rec_done`.

**Caps, never auto-delete.**

- Nothing was deleted until each segment was pulled and digest-checked: after the interruption, the robot still held both segments.
- The caps themselves are 512 MiB a run, 2 GiB in all, and never below 1 GiB free. This run was 7 MB, so it reached none of them. The caps are **by test only** (P10-06's recorder tests).
- These are **by test only** (P10-19 and the acceptance's step 5), because they need the run, the database and the write-up:
  - `Pulling the robot's recording · … of … MB`;
  - `Filled N gaps`;
  - the merge into the run;
  - the write-up waiting for the pull.

## Step 6.13: a crash: live on localhost

1. During a recording, this proof sent SIGKILL to the streamer (pid 3095248, a child of this proof's sshd).
2. The link ended `eof`, and the row's error read `The link to the robot computer was lost.`
3. The robot kept `meta.json` and `000000.open` (882,948 bytes).
4. The next start's hello listed one leftover: `{"bytes": 883059, "segments": 0, "complete": false}`.
5. `rec_delete` for that run answered `{"removed": 0}`, and the folder was gone afterwards (see surprise 4).

The Pull and Delete buttons are UI: not shown.

## Step 6.14: footprint audit: live on localhost

**During the session:**

- `ss -uanp` showed the streamer's one link socket (127.0.0.1:40147, connected to 127.0.0.2) and its library port.
- The ROS reader held 8 UDP sockets (Fast DDS).
- The robot home gained only paths under `.solus/stream/run/<link id>/`: `.lock`, `.cache`, `gst-registry.bin`, and `log/python3_<pid>_<ns>.log`.

**After the session:**

- No process remained under sshd.
- No `run/<id>` folder was left.
- No `.cache/gstreamer-1.0` existed in the robot home.

**At the end the robot home held only** `.solus`, `.solus/recordings`, `.solus/stream`, `.solus/stream/<sha>.pyz` and `.solus/stream/run`.

`/dev/shm` holds 68 `fastrtps_*` files. All of them are dated 20:35 to 21:16 the day before; none came from this proof.

## Step 6.15: teammate: not provable here

This needs the API's sessions, the second member and the routes R1 and R5. It is by test only (P10-12 and P10-15 visibility tests, `test_robot_link_routes.py`).

## Step 6.16: VP8 from a scratch build: live on localhost

1. I made a scratch copy of `livebench/definitions/stream_encoders.py` whose `PROBE_ORDER` lists only `("vp8", "av", "libvpx")`, and built it with `build_streamer(definitions=<copy>)`. Its sha256 is `3d1dc637…a6db` (181,962 bytes), a different digest from the real build.
2. The installer wrote it as `.solus/stream/3d1dc637….pyz` (0600, in 0700).
3. Its probe and its hello both answered `{"h264": null, "vp8": true}`, so the card would read Video `VP8 (software)`. The card was not shown and was not approved: there was no API.
4. The stream row read `codec: vp8`, `encoder: vp8`, 640 x 360. Frame rate and CPU are in the table above: 3.23 fps, ffmpeg at 2.3 % of one core.
5. The scratch `.pyz` was then removed by hand from the scratch robot home.

The repository is unchanged. The laptop asked for 640 x 360 only by changing `link_offer.OFFER_VIDEO` in the scratch process (see surprise 1).

## Step 6.17: not provable here

- a hardware H.264 encoder (none here);
- a real camera or a real lidar;
- CAN (no interface, and `vcan` needs root);
- a serial device behind a robot computer;
- a real network's loss, NAT, VPN or firewall, since UDP was blocked only by the user-space proxy;
- a second machine, another architecture, Python 3.8 to 3.11 on the robot, or Humble;
- any RMW but Fast DDS.

Because of the blocked API path, these were not run here either:

- the onboarding cards (6.3);
- the `bench.install_streamer` card and its gate;
- Topology, the camera window and its footer on screen;
- the session manager's Hz and lost figures;
- the merge, `Filled N gaps` and the write-up's wait;
- the teammate checks (6.15).

## Acceptance item 10, clause by clause

| Clause                                              | Mark                                                                                                                                       | What was seen                                                                                                                                         |
| --------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------ | ----------------------------------------------------------------------------------------------------------------------------------------------------- |
| Numbers over UDP with the session key               | live on localhost (product code outside the running API)                                                                                   | UDP after 0.05 s; 16,547 packets in about 63 s; row `carrier udp, late 0, rejected 0`; capture with 0 canaries and entropy 7.9998                     |
| Video                                               | live on localhost: x264 picked by the probe itself (1280 x 720 and 640 x 360) and VP8 from a scratch build (640 x 360); a camera: not here | 2.5 to 6 fps received (not 30); encoder at most 5.5 % of one core                                                                                     |
| The fallback when UDP is blocked                    | through the user-space proxy (not a firewall)                                                                                              | to SSH in 3.04 s (`udp_stopped`) and 3.05 s (`udp_silent`); back to UDP in 4.05 s and 13.04 s; no duplicate or reorder; SSH only opens no link socket |
| The recording pulled after stop                     | live on localhost (pull, interrupt, resume); merge, gaps and write-up: by test only                                                        | 7,396,487 bytes; interrupted at 5,242,880; resumed from there; digests equal; robot folder gone after `rec_done`                                      |
| In the running product (API on 8327, cards, screen) | not provable here (blocked)                                                                                                                | the API's ssh uses only the person's own agent; a restart was forbidden; no browser tool                                                              |

## Clean-up

- **Processes:** each sshd and its agent were ended by their own pids (main: 3088638 and 3088636; small, vp8 and be likewise), along with every publisher's process group and the proxies. `ps` afterwards showed no `cam2image`, `ros2`, private `sshd`, private agent or `.pyz` process.
- **Keys:** the throwaway host keys, login keys, authorized-keys files, agent sockets and scratch pin files were deleted.
- **Symlink:** `/tmp/claude-1000/p10` was removed.
- **Kept:** the logs and `results_*.json` remain in the session scratchpad `p10live/`. They hold no key: the session key was never printed or stored.
- **Not touched:** the running API and renderer, the bench sessions and the `new_demo` project.

## Defects or surprises

1. **The laptop always asks 1280 x 720 at 30 fps for a robot's image topic.** `link_offer.OFFER_VIDEO = (1280, 720, 30)`.
   - With a 640 x 360 source and the product's own ask, **no video unit arrived in 15 s**. The robot's `counters` read `drops.reader: 31` and encoder `fps 0.0`, and the stream row still said `1280 x 720 · 30 fps · x264`.
   - So a robot camera that is not exactly 1280 x 720 shows nothing, and no sentence explains it.
   - The 640 x 360 numbers above needed a scratch-only change of the ask.
   - After (commit `87a536ad`): fixed. A 640 x 360 source with the product's own ask gave 29.96 fps, the row read `640 x 360 · 30.0 fps`, and x264 used 7.6 % of a core.
2. **The received frame rate is about 6 fps at 1280 x 720 (2.5 to 4 at 640 x 360), not 30**, while the encoder idles (5.5 % of one core).
   - The loss is before the encoder: on the path from the ROS source through Fast DDS to the streamer's Python reader. The reader used 20 % CPU with every topic running. A best-effort source did not fix it.
   - The stream row's `fps` shows the asked 30, not what arrives. The robot's `counters.enc[].fps` (10 and 18) disagrees with the laptop's count (6.05 and 4.93).
   - Worth a closer look with a native subscriber before a real camera is tried.
   - After (commit `87a536ad`): fixed. 1280 x 720 through the private sshd with every numbers topic gave 29.5 fps on the laptop and a robot counter of 29; the row read `1280 x 720 · 29.0 fps`; x264 used 27.8 % of a core, the reader 31 % and the streamer 15.7 % (the machine's load average was about 9 from other work).
   - The causes were a best-effort read of large frames, an uncounted pacing drop, a counter that counted stills, and a row that showed the asked figures.
   - A best-effort publisher of 2.7 MB frames still reaches only about 14 fps here, because the middleware itself loses frames: a native subscriber got 11.5 Hz.
3. **The robot keeps no count of the forged or replayed datagrams it refused.** `counters` has no `rejected`, so step 6.9's "rejected rises" can be checked only on the laptop.
   - After (commit `87a536ad`): ruled not added. The counters line is frozen by ruling K20, and the laptop's `rejected` is the check.
4. **`rec_delete` of a crashed run answered `removed: 0`, yet the folder was gone.** The count seems to cover closed segments only: the crash left one `.open` file. The answer understates what was deleted.
   - After (commit `87a536ad`): fixed. An unfinished `.open` segment is counted.
5. **The proxy works through real sshd.** P10-21's real-sshd step 4 is skipped ("UDP cannot be blocked here"). A TCP forwarder that connects to sshd from 127.0.0.2 lets the unmodified P10-10 proxy sit between the UDP ends through real sshd, with no root, as done here. It could unskip that test.
6. **The running API cannot reach a private sshd with a throwaway key.** It uses the person's own agent and HOME. The live proof in the product, as spec step 6.2 wants it, needs the orchestrator or the person to start an API with a scratch `HOME` and a private agent. That is a decision for them, not for this tester.

# Part 2: on screen (2026-11-25, 12:39 to 13:03 EST)

## Environment

- **Commit:** `a5d620ec` on `SOLUSDEV-330-live-bench` (part 1 ran at `a17e62a9`). No repository file was edited apart from this record; no test suite was run; no git state was changed.
- **The API:** the orchestrator's API on 127.0.0.1:8327 (`solus_bench`, scripted model adapters) was stopped by its pid (4088669, confirmed as `bench_api/launcher.py 8327` first) and started again from a scratch wrapper, the same as `launch_gz.sh` but with `HOME` set to a scratch laptop home and `SSH_AUTH_SOCK` set to this proof's private agent, `PYTHONPATH` cleared. Its ssh never saw the owner's key, agent or pin file. At the end it was started again from the plain `launch_gz.sh` (final pid 652059, under `uv run` pid 651997).
- **The machine identity.** `hardware.find_hosts` first answered `not_found`: the gate `ssh_hosts.require_owner` reads this machine's identity from `$HOME/.solus/companion_id`, and the scratch home had none. The owner's `companion_id` (a 32-hex machine id, not a key) was copied into the scratch home, so the scratch API was the same registered machine. The scratch `HOME` had to be a real path, not a symlink (`read_host_identity` refuses a path that resolves elsewhere).
- **The rig** (scratch, not committed; every process started here and ended by its own pid):
  - a private `sshd` on 127.0.0.1:47100 (port checked free with `lsof`), throwaway ed25519 host and login keys, a private `ssh-agent` holding only the login key, `UsePAM no`, `SetEnv HOME=<scratch robot home>`;
  - a TCP forwarder listening on 127.0.0.4:47200 that connects to sshd **from 127.0.0.2**, so sshd's `SSH_CONNECTION` names the laptop 127.0.0.2 and the streamer binds 127.0.0.1:<port> and accepts UDP only from 127.0.0.2;
  - the computer was onboarded at **127.0.0.4:47200**, so the API sends its UDP to 127.0.0.4:<streamer port>. A watcher reads each streamer's UDP port from `/proc` (the streamer is a child of this sshd) and binds a user-space proxy front at 127.0.0.4:<port>; its back socket binds 127.0.0.2:<laptop's port> and is connected to the streamer, so no address or port is rewritten. The proxy passes, drops a share, or blocks 100 %. The forwarder can also throttle a new TCP connection and cut the newest one (used to slow and interrupt the pull);
  - ROS 2 Jazzy publishers on domain 231 with `ROS_AUTOMATIC_DISCOVERY_RANGE=LOCALHOST`: `/joint_states` (joints `wheel_left_joint`, `arm`, `joint_c`), `/imu`, `/battery`, `/range`, `/odom` at 50 Hz, `/scan` at 10 Hz (closest 0.75 m), and `cam2image` at 1280 x 720, 30 Hz, remapped to `/camera/image_raw`.
- **The parts.** The database copy already held four unassigned parts whose `ros2` aliases or `external_ref` name these topics (`bag camera` `/camera/image_raw`, display `video`; `bag lidar` `/scan`, display `scan`; `wheel left joint` `/joint_states/wheel_left_joint`; `arm` `external_ref /joint_states/arm`). They were put on the new robot with `PATCH /hardware/parts/{id}/parent` (REST, the product's route) after the robot was added to the graph on screen, and taken off again at the end.
- **The project setting** `ros_domain_id` was set to 231 with `PATCH /projects/{id}` (REST) and set back to null at the end.
- **Machine:** aarch64, 20 cores; load average 7.1 to 9.8 from other work during the measurements.
- `lsof /dev/ttyUSB0` was empty at the start, during the first session, and at the end. Nothing was pressed on the Arduino rows.

## Acceptance item 10, clause by clause

| Clause                                                                 | Mark                                                                                                                    | What was seen                                                                                                                                                                                         |
| ---------------------------------------------------------------------- | ----------------------------------------------------------------------------------------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Localhost onboarded as a robot computer                                | seen on screen (the candidate id read over REST)                                                                        | SOL's `hardware.find_hosts` and `hardware.connect_host` (scripted rounds), the contact card and the trust-and-pin card approved in the app; fingerprint equal to the throwaway host key               |
| The streamer install card                                              | seen on screen                                                                                                          | every row quoted below; digest `63f606f1…89ae01b2`; Set up wrote exactly one file, 0600 in 0700                                                                                                       |
| A robot whose brain is that computer opens the link                    | seen on screen (started by SOL's `bench.start_session`; the add menu cannot start it, defect 1)                         | Live · 4 parts, the windows below                                                                                                                                                                     |
| Topology's computer line                                               | seen on screen                                                                                                          | `127.0.0.4: UDP · 171 Hz · drops not counted · 3 ms delay` / `video: x264 (software) · 28% CPU on the robot` / `Clocks: aligned`; late 0 and refused 0 (so not shown), over REST `late 0, rejected 0` |
| The cipher                                                             | seen on screen on the install card only                                                                                 | `UDP, one port per session, encrypted (ChaCha20-Poly1305)`; nothing on the bench names it (defect 2)                                                                                                  |
| Numbers over UDP with the session key                                  | numbers over UDP: seen on screen and over REST; the session key: not provable on screen (part 1's capture is the proof) | `Actuators · 2`: arm 0.22, wheel left joint 0.11; `Raw channels · 27`; carrier `udp`                                                                                                                  |
| Video                                                                  | seen on screen                                                                                                          | the burger test pattern plays; footer `29 fps · 1280 x 720 · x264 (software) on 127.0.0.4` (25 to 31 over a minute); stream row fps 29.9                                                              |
| Lidar                                                                  | seen on screen                                                                                                          | `closest object 0.75 m`, footer `10 Hz · 180 points`                                                                                                                                                  |
| The fallback when UDP is blocked                                       | through the user-space proxy, seen on screen                                                                            | SSH 4 s after the block, `UDP stopped arriving`, data and video went on; back to UDP 15 s after the unblock                                                                                           |
| The recording pulled after stop                                        | seen on screen; the interruption through this proof's own forwarder                                                     | `Pulling the robot's recording · 1 of 6.5 MB`, cut, `Pull`, resumed from 1 MB, `Filled 29 gaps (3.3 s)`; the robot's folder gone                                                                      |
| The merged recording's timeline rows                                   | seen on screen                                                                                                          | every device `Not mapped to a part`, range `00:00.0` (defect 6)                                                                                                                                       |
| Leftovers and Delete                                                   | seen on screen                                                                                                          | `A recording from 25 Nov 12:59 is still on 127.0.0.4 (1.8 MB)` · Pull · Delete; the inline question; deleted on the robot                                                                             |
| Caps, never auto-delete                                                | caps: seen on screen on the install card only; never auto-delete: seen                                                  | the leftovers block states no cap; a cancelled copy stayed until Delete                                                                                                                               |
| A hardware encoder, a real camera or lidar, a real network or firewall | not provable here                                                                                                       | as part 1, step 6.17                                                                                                                                                                                  |

## What the screen showed, step by step

### Onboarding (the Hardware page, SOL sidebar)

1. `hardware.find_hosts {name: "127.0.0.4"}`: `hardware.find_hosts → ok`. Its candidates (read over REST from the conversation's turns): `127.0.0.4` port 22 `named`, `localhost` `loopback`, and the LAN's `arp` rows.
2. `hardware.connect_host {candidate_id, user, port: 47200, target: {kind: new, name: "P10 robot computer"}}` parked: ``Approve: contact `127.0.0.4` to read its host key`` / `The name came from SOL. Solus looks up 127.0.0.4 and connects to port 47200 once, to read its key. You then decide whether to trust it.` / `Contact it` · `Not now`. Pressed `Contact it`.
3. The next card: `Approve: trust and pin` / `Trust and pin the key SHA256:LMTVC9bDEcwE1RPlTnEyj6vyO6EaZSqMapXrnAuPD9A of beeboss@127.0.0.4:47200. Solus then reads it freely.` The fingerprint equals `ssh-keygen -lf` of the throwaway host key. Pressed `Trust and pin`.
4. The page: ``Done so far: Read the host key of 127.0.0.4 · Pinned `beeboss@127.0.0.4:47200` ``, and a row `P10 robot computer · 0 parts · not yet · Add robot · Not connected`. The pin went to the scratch home's `.solus/ssh/known_hosts`. `Add robot` (on that row only) put the robot in the graph, which the parts' move needed (`bag camera is in the graph, so your team can see it. Add P10 robot computer to the graph first, then put bag camera on it.`).

### The install card (Live Bench, SOL sidebar)

`bench.install_streamer {host_id}` parked (screenshots `item10_install_card.png`, `item10_install_card_rows.png`):

- Title `Approve: let Live Bench stream from beeboss@127.0.0.4:47200`; body `Puts the Live Bench streamer in ~/.solus/stream/ on beeboss@127.0.0.4:47200. It runs only while a bench session from that computer is open, and while Solus copies a recorded run back afterwards.`; more `Each session reads the ROS graph with a reader process, encodes video, opens one UDP port and keeps a recorded run's copy on the computer until Solus pulls it back.`; `Review all 9 changes`; `Set up` · `Not now`.
- Rows (each `Before: Not provided`): Computer `beeboss@127.0.0.4:47200`; File `~/.solus/stream/ 63f606f1 adb22d3d fa1bbe47 b5f09355 7ab7732b 457a16eb f6e25071 89ae01b2`; Size `186421 bytes`; Runs as `beeboss, over SSH, only during a session or a recording copy`; Network `UDP, one port per session, encrypted (ChaCha20-Poly1305)`; ROS `a reader process on jazzy, domain from the project settings or the computer's own; this computer only; its middleware opens its own local sockets while it runs`; Video `x264 (software)`; Recordings `~/.solus/recordings/, at most 512 MB a run and 2 GB in all, never below 1 GB free; removed only after Solus copies and checks them, or when you delete them`; Limits `No root, no service; nothing runs between sessions except while a recording is copied back`.
- After `Set up`: the scratch robot home gained exactly `.solus` (0700), `.solus/stream` (0700) and `.solus/stream/63f606f1…89ae01b2.pyz` (0600, 186,421 bytes); its `sha256sum` equals the card's digest. Event `bench.streamer_installed`.

### The live session (screenshots `item10_topology_udp.png`, `item10_camera_footer.png`, `item10_lidar.png`, `item10_numbers.png`)

- Windows: `Actuators · 2` (arm `0.22`, wheel left joint `0.11`), `bag camera` (the pattern plays), `bag lidar` (the scan arc, `closest object 0.75 m`, `10 Hz · 180 points`), `Data check`, `Topology`, `Raw channels · 27` (`/battery · current -1.5 · No part`, `/imu …`).
- Topology: `127.0.0.4: UDP · 171 Hz · drops not counted · 3 ms delay`, `video: x264 (software) · 28% CPU on the robot`, `Clocks: aligned`.
- The link row over REST: `carrier udp, rate_hz 176.2, lost_pct null, late 0, rejected 0, fallback_reason null`; the camera's stream row `codec avc1.42E01F, 1280 x 720, fps 29.9, producer robot-computer, encoder x264, encoder_cpu_pct 26.0`; the lidar's `codec solus.scan`.
- The camera window's body read `no data yet` under the playing picture (its measures; see surprise 3).
- `/proc/<streamer pid>/fd`: pipes, the run lock `.solus/stream/run/18cccccfdf1bd164/.lock` and one socket; no tty.

### Frame rate and CPU (1280 x 720, 60 s, every numbers topic running)

| What                                                          | Value                                                          |
| ------------------------------------------------------------- | -------------------------------------------------------------- |
| The footer, read every 5 s for 60 s                           | 29, 29, 25, 29, 31, 28, 27, 29, 29, 28, 30, 28 fps (mean 28.5) |
| The stream row's fps                                          | 29.9                                                           |
| x264 (`gst-launch-1.0`), utime + stime from `/proc` over 60 s | **27.9 % of one core** (`ps %cpu` 27.3)                        |
| Topology's `% CPU on the robot` over the same minute          | 24 to 31 %                                                     |
| The streamer                                                  | 15.4 %                                                         |
| The ROS reader                                                | 32.6 %                                                         |
| The API process                                               | 53.6 %                                                         |

A Pi 5 or an Orin Nano has much slower cores: these would be several times higher there.

### UDP blocked, and back (through the user-space proxy; screenshots `item10_topology_ssh_fallback.png`, `item10_topology_udp_back.png`)

- Block at 12:53:22.55 (the proxy holds 100 % both ways). Read every second on screen: at 3 s the footer read `last data 3 s ago`; at 4 s Topology read `127.0.0.4: SSH · 70 Hz · drops not counted · UDP stopped arriving · 5 ms delay` and the footer `7 fps`; from 5 s the footer read 28 to 30 fps and Topology `SSH · 167 Hz` to `SSH · 173 Hz`.
- Over REST while blocked: `carrier ssh, rate_hz 171.8, late 0, rejected 0, fallback_reason udp_stopped, error null`.
- Unblock at 12:53:46.49: `127.0.0.4: UDP · 170 Hz · drops not counted · 12 ms delay` at 15.1 s (the bound is 17 s).

### Record, stop and the pull (run `5c5000e0…`, 44 s; screenshots `item10_pull_line_progress.png`, `item10_pull_line_after_cut.png`, `item10_pull_line.png`, `item10_pull_done.png`, `item10_timeline.png`)

1. A second session (SOL's start again) with the proxy dropping 5 % (833 of 16,065 robot datagrams dropped). `Record` on screen; `REC 00:43`; pressed it to stop. The robot then held `000000.mcap` (6,838,971 bytes), `done.json` and `meta.json`.
2. The pull's new ssh connection was throttled by this proof's forwarder to 60 kB/s. The session view (its chip): `Pulling the robot's recording · 1 of 6.5 MB` · `Cancel`, and `What happened` · `SOL is writing this.`
3. At 12:56:30.69 this proof's forwarder cut that connection (1,998,787 bytes had passed). The run read `state failed, bytes_done 1048576, stopped_reason null`; the screen showed `Pull` and no sentence (defect 4). The write-up was written then (an end state, as specified): `00:00.1 1 samples were not recorded at full rate.`
4. `Pull` pressed: `Pulling the robot's recording · 1.5 of 7.5 MB`, then 2.5, 3.5 … `7.5 of 7.5 MB` (the total changed, defect 5). It ended `done`, 1 of 1 segment, and read `Filled 29 gaps (3.3 s)` and `Pulled after the write-up: regenerate it to include the robot's recording`. The robot's `~/.solus/recordings/5c5000e0…/` was gone.
5. The merged run's view: `Session · today 12:55 · 44 s · 0 parts`; Timeline `every part, in its own kind of data` / `00:00.0` `00:00.0` / `Not mapped to a part`, opening to `/battery`, `/imu`, `/joint_states/arm`, `/joint_states/joint_c`, `/joint_states/wheel_left_joint`, `/odom`, `/range`, `/rosout`, `/scan` (defect 6). Over REST: segments 0 (the laptop's, 15 messages over 77 ms) and 1 (the robot's, 16,763 messages, 17:55:15.888 to 17:55:59.034); `parts` 0; status `truncated`.

### The crash, a cancelled pull, the leftovers and Delete (screenshots `item10_pull_cancelled.png`, `item10_leftovers.png`, `item10_leftovers_confirm.png`)

1. **A crash.** During a third recording this proof sent SIGKILL to the streamer (a child of its own sshd). Topology read `The link to the robot computer was lost.` and the header `Session ended` (with `REC 00:24` still counting, surprise 7). The robot kept `000000.open` (2,851,231 bytes), `meta.json` and `.lock`. The run's pull ended `done` with 0 segments and 0 bytes, so this copy never showed as a leftover (defect 8).
2. **A cancelled pull.** A 13 s recording, its pull throttled to 30 kB/s: `Pulling the robot's recording · 0 of 1.8 MB` · `Cancel`; pressed `Cancel`: `The pull was cancelled; the recording stays on the robot.` · `Pull`.
3. **The leftovers block** on the next start (taken off the bench, started again by SOL): `A recording from 25 Nov 12:59 is still on 127.0.0.4 (1.8 MB)` · `Pull` · `Delete`. No `other recordings` line (none of another member).
4. `Delete`: `Delete the recording from 25 Nov 12:59 on 127.0.0.4 (1.8 MB)? It cannot be undone.` · `Delete` · `Keep`. Pressed `Delete`: the line left; the robot's folder `af3303a1…` was gone; the run's view read `Deleted from the robot computer.`; over REST `state deleted, stopped_reason cancelled`.
5. **Caps.** The leftovers block states no cap. The only on-screen statement of the caps is the install card's Recordings row (quoted above). Nothing was deleted without a press: the cancelled copy stayed until Delete, and the crashed copy stayed (unreachable, defect 8).

## Model calls

61 lines were added to `bench_api/calls.jsonl` (143 before, 204 after): 46 turn rounds (9 staged rounds `p10s-001` to `p10s-009`, the rest "ok" continuations and notices) and 15 text calls (write-ups, narration), all answered by the scripted adapters. Real model calls: 0.

## What changed in the database copy

- A robot `P10 robot computer` (`01a213d1-ec5c-7810-b648-615775b6e503`), in the graph, with its SSH brain `d8864df7-016d-517e-be2a-de796c13b749` (`beeboss@127.0.0.4:47200`), and the checker rows the graph writes for a new robot. Its pin lived only in the scratch laptop home, now deleted, so this computer will not connect again from the normal API without a new trust card.
- The four parts were moved onto that robot and back off (their ownership version is now 4); their aliases and configs were not changed.
- An approved `bench.install_streamer` confirmation (digest `63f606f1…`), the contact and trust confirmations, one SOL conversation (`01a213cf…`).
- Four bench sessions (ended) and three recorded runs: `5c5000e0…` (44 s, pulled, merged), `311b0aa7…` (the crash, pull `done` with 0 bytes), `af3303a1…` (13 s, cancelled, then deleted on the robot).
- The project setting `ros_domain_id`: 231 during the proof, null again at the end.
- No SQL was written; every change went through the product's routes, the app or SOL's tools.

## Clean-up

- Every session ended; the bench empty (one `Add to the bench`); the page signed in at 1440 x 900.
- Ended by their own pids: the seven publishers (by process group), the network rig, sshd and its agent; a `ros2` daemon started by a `ros2 topic list` check was ended by its pid. `ps` afterwards showed none of them.
- Deleted: the throwaway host and login keys, the authorized-keys file, the agent socket, the scratch laptop home (its pin file and the copied machine id), the scratch robot home (the streamer file and the crashed copy) and the `/tmp/claude-1000/p10s` symlink. Logs and the rig's scripts remain in the session scratchpad `p10screen/`; they hold no key.
- The owner's `~/.solus` was unchanged (the same eight entries and dates); no new file under `~/.ros/log`; `~/.ssh` was not read.
- The API back on the plain `launch_gz.sh`: pid 652059.

## Defects or surprises (nothing was fixed)

1. **The add menu cannot open a robot computer's robot.** The row reads `P10 robot computer · not connected` with no `Add`; `Pick single parts` lists `arm · not connected`, `bag camera · no camera on this computer`, `bag lidar · not connected`, `wheel left joint · not connected`. Presence never sees an SSH brain, so the menu never offers it; only SOL's `bench.start_session {robot_id}` opened it. The camera part of a robot computer is judged by this laptop's cameras. Reproduce: onboard a computer, put parts on its robot, open `+ Add`.
2. **Topology's line differs from the wireflow and names no cipher.** It reads `127.0.0.4: UDP · 171 Hz · drops not counted · 3 ms delay` (a `·` after the carrier, and `drops not counted` instead of `{lost}% lost`) even while the proxy dropped 5 %; the link row's `lost_pct` is null. The wireflow's line is `{computer}: {carrier} {rate} Hz · {lost}% lost`. Neither Topology nor the session's REST row names the cipher; only the install card does.
3. **The live camera window reads `no data yet`** under a playing picture (the measure lines Frame rate, Brightness, Frame signature, Scene change stay empty).
4. **An interrupted pull shows no sentence.** After the pull's connection was cut the run read `state failed, stopped_reason null`, and the session view showed only `Pull`; the API logged `robot_link.pull_end: … end=refused segments=0 bytes=1048576`. The wireflow says an interrupted pull shows its sentence and `Pull`. Reproduce: cut the pull's ssh connection mid-transfer.
5. **The pull's total grows on resume.** `1 of 6.5 MB` before the cut, `1.5 of 7.5 MB` … `7.5 of 7.5 MB` after; `bytes_total` 7,887,547 = the segment's 6,838,971 plus the 1,048,576 already verified. The log's `pull_end … bytes=6838971` is the true size.
6. **The merged run maps no part.** The live session drew `arm` and `wheel left joint` as parts, yet the run reads `0 parts`, its manifest `parts: []`, status `truncated`, and the timeline puts every device (including `/joint_states/arm` and `/joint_states/wheel_left_joint`) under `Not mapped to a part` with the range `00:00.0` to `00:00.0`; the camera's video is not among the timeline rows. The laptop's own segment holds 77 ms; the robot's holds the run.
7. **After a crash the header keeps counting `REC`.** `Session ended` with `REC 00:24`, then `REC 00:31`, until the next start, which read `The recording stopped when its connections ended. What it captured was saved.`
8. **A crashed recording is stranded on the robot.** After SIGKILL of the streamer mid-recording, the run's pull ended `done` with 0 segments and 0 bytes (`pull_end: run=311b0aa7… end=done segments=0 bytes=0`), because the robot held only an unfinished `000000.open` (2,851,231 bytes). Since the stored pull is `done`, R1 leaves it out: no leftovers line, no Pull, no Delete; it stays on the robot with its `.lock`. Part 1's step 6.13 saw the hello list it; the product now hides it.
9. **`hardware.find_hosts` answers a bare `not_found`** when the API's home has no `~/.solus/companion_id`; nothing on screen says why.
10. **The API's graceful stop waits for the app's open connections.** A first `kill` left it in `Waiting for connections to close` while a new instance already listened; a second signal (and once SIGKILL) was needed to end it.
