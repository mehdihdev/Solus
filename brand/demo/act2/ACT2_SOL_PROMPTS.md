# Act 2 — SOL prompts that work (tested 2026-11-29)

Project: **lerobot so101** (Onshape `SO101 Assembly new2.stp`, KiCad `lerobot-stuff`, local `~/lerobot` clone).
Video: `act2_sol_run_8x.mp4` (this folder; 8x speed; Onshape → KiCad → code).
Raw footage (2026-11-29, use the v2 takes): `raw/act2_onshape_raw_v2.mov` (5.5 min: before-orbits of
Part Studio and gripper v3, SOL's four cards, tab switch at the insert, after-orbits, clearance) and
`raw/act2_kicad_raw_v2.mov` (10.3 min: KiCad zooms to the parts after every write, ends on a
close-up of the finished harness, ERC 0/0). 1080p copies sit beside them.

## Before you record

1. Settings → **Python for local tools** → Install (Code, KiCad, Local must say READY). Done on this Mac.
2. SOL in **Build** mode. In Build, reviewed KiCad and code writes run without a card; Onshape
   sketch / extrude / insert / move still show an approval card.
3. Warm KiCad once in a throwaway chat: `Run ERC on lerobot-stuff/lerobot-stuff.kicad_sch.`
   (the first ERC after a restart can time out at 30 s).
4. Onshape budget: the local meter was at 3,482 of 5,000 after testing; SOL's Onshape work pauses
   at 3,500 (70%). A full step 1 costs about 100 calls. Raise `SOLUS_ONSHAPE_ANNUAL_CALL_ALLOWANCE`
   or wait, or step 1 will stop partway.
5. Start clean: no `Wrist Sensor Bracket*` features or bracket instances in Onshape, empty
   `lerobot-stuff.kicad_sch`, no `wrist_sensors.py` / `so101_wrist_sensors.py` in `~/lerobot`.

## Prompt 1 — Onshape (one new SOL chat)

> Give the follower arm a wrist camera and a range sensor, and measure how the wrist really moves.
> Parts: a 32 x 32 mm USB camera module (4 x M2 holes on a 28 mm square, 15 mm lens), a Pololu
> VL53L1X carrier (13 x 18 mm, 2 x M2 holes 13 mm apart) and a GY-521 MPU-6050 IMU (21 x 16 mm,
> 2 x M3 holes 15 mm apart), all wired to the Jetson Orin Nano. Step 1, Onshape: in the gripper
> Part Studio, sketch the bracket on the wrist block's (blocco_giunto_polso) large flat face as a
> 70 x 40 mm plate centred 45 mm to the side of the block's centre, so 10 mm overlaps the block and
> the rest sticks out beside the gripper, with all the sensor holes on the part that sticks out.
> Extrude it 3 mm as a new part named Wrist Sensor Bracket. Then insert it into the **gripper v3
> sub-assembly** (where the wrist block is a top-level part), align it to the wrist block so it sits
> where it was designed, and check its clearance against both fingers.

Cards to approve: sketch → extrude → insert → move (align). SOL then runs `onshape.check_clearance`
(no card) and reports the gap to each finger, stating it is a bounding-box check at the current pose.
At the end SOL asks whether to add mounting geometry for a fastened mate: answer **Leave aligned only**.

Recorded 2026-11-29 in one take (`raw/act2_onshape_raw.mov`, 3 min, about 60 Onshape calls):
four cards (sketch, extrude, insert, align), then `check_clearance` reports 42.95 mm and
46.21 mm to the two fingers (bounding-box check at the current pose). The bracket lands in
the gripper v3 sub-assembly beside the wrist block. During the take the browser stayed on the
Part Studio and switched to the gripper v3 tab after the insert, so the assembly appears at
the end of the clip.

## Prompt 2 — KiCad (KiCad open beside Solus; recorded 2026-11-29, `raw/act2_kicad_raw.mov`)

> Draw the wrist sensor wiring in lerobot-stuff/lerobot-stuff.kicad_sch as an I2C harness to the
> Jetson Orin Nano. Place three Connector_Generic:Conn_01x04 symbols side by side and label every
> pin with a net label: J1 "Jetson I2C (hdr 1,3,5,6)": pin 1 +3V3, pin 2 SDA, pin 3 SCL, pin 4 GND.
> J2 "VL53L1X": pin 1 +3V3, pin 2 GND, pin 3 SCL, pin 4 SDA. J3 "GY-521 MPU-6050": pin 1 +3V3,
> pin 2 GND, pin 3 SCL, pin 4 SDA. Then run ERC. The camera plugs into the Jetson USB port with its
> own cable, so it needs no symbol.

With the sheet open in KiCad, every write is an approval card (15: 3 symbols + 12 labels); after
each Approve, Solus saves, writes and reloads the open sheet, so the part appears live. SOL stops at
its per-turn limit twice; each time send:

> Finish the wiring and run ERC.

Result: J1–J3 named as asked, all 12 labels on the right pins, ERC 0 errors / 0 warnings
(about 7.5 minutes of footage).

Must-haves: start `pnpm dev:all` from a shell that has macOS Accessibility (the Claude Code
terminal panel on this Mac), or the live KiCad step times out; open the sheet in KiCad's
Schematic Editor and Save it once (KiCad rewrites a fresh file, and a write planned against
the unsaved form goes stale). Fixed for this take: 7a330c43 (SOL's own dry runs no longer raise
cards), 2e087011 and 92ff5f3b (SOL kept losing the pin map from its context after a few cards).

## Prompt 3 — Code (same chat)

> Skip reading the existing code. Write two new files in the lerobot folder with machine.write_file:
> src/lerobot/robots/so_follower/wrist_sensors.py with small smbus2 drivers for the VL53L1X (0x29,
> distance in mm) and the MPU-6050 (0x68, accel and gyro) on I2C bus 7, and
> examples/so101_wrist_sensors.py that opens the wrist camera with OpenCV on /dev/video0 at 640x480
> 30 fps and prints the range, IMU and frame size in a loop.

Result: two files (157 + 122 lines) that compile; not run on hardware.

Editing the existing LeRobot robot config ("add the camera and range to the robot config") is not
possible yet: SOL reads repo code only through graph `code_file` entities, and this project's GitHub
source is `mehdihdev/lerobot-arm`, not the `huggingface/lerobot` clone on disk. Link the matching
repo (or a fork) and the plain prompt "add the camera and range sensor to the SO-101 follower config"
should work.
