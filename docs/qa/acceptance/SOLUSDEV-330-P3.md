# SOLUSDEV-330 P3 live check (one time axis)

Run on 2026-11-19 against the database copy `solus_bench`, Redis database 1, and the real API process on `127.0.0.1:8327` with the scripted model providers; the renderer ran without Electron, from the worktree, on port 5183, driven in a browser by an Opus agent; member A on `new_demo`. The replay root is `/home/beeboss/solus-bench-data/replay` (the launcher's `SOLUS_BENCH_REPLAY_ROOT`).

Two passes:

- **Pass 1** (16:55 to 17:24, API on `cee4cbb7`, the whole P3 build): every step of the plan (P3 spec section 5 step 5).
- **Pass 2** (18:57 to 19:27, API on `21aad785`, P3 with its first review round fixed): the Arduino half again (steps 5.3 to 5.5), after the test setup below.

Hardware and data: the real Arduino on `/dev/ttyUSB0` (a CH340 bridge; it prints nothing: decision 8), and the dev `replay` provider playing three captures through the real drivers. Your sentence "the Arduino's samples land at the current time, not in 1970" needs a board that prints the library's lines. It is met here on a **replay**: a since-boot capture played through the real `lb06` driver and every step after the transport, beside a host-clocked session. The real port was opened in step 5.7 and stayed silent.

Screenshots are in the session's scratchpad under `bench_ui/` (`shot_p3_*.png` for pass 1, `shot_p3b_*.png` for pass 2). The agents' full records are `p3_live_record.md` and `p3_live_record_pass2.md` in the same scratchpad.

## The captures (pass 1, step 5.2)

Built into the replay root by the repo's generator `livebench/tests/fixtures/make_since_boot_capture.py` (not committed):

- **A**, `serial_lb06_since_boot.json`: 90 s at 50 Hz in the `lb06` line format, binding `port-5-1.2.3`, channels `ch0.value` and `ch1.value`; 4,500 frames; `ts_us` since boot starting at 2^32 − 30 s (`4264967296` at seq 0), so the 32-bit `micros()` counter wraps 30 s in (`ts_us 0`), then a board restart 60 s in (`seq 0`, `ts_us 3000000`).
- **B**, `serial_json_host_stamped.json`: the fake arm's six positions as flat JSON lines with no `ts_us` and no `seq`, 120 s at 20 Hz (2,400 lines).
- **C**, `fake_arm_stall.json`: byte-identical to the repo's `serial_fake_arm_stall.json` (first `ts_us` 2026-10-25T00:00:00Z), unmodified (P2 had to rewrite it to the present).

## Step by step

| Step | What                                                   | Pass    | Seen                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                          |
| ---- | ------------------------------------------------------ | ------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| 5.3  | B, a host-clocked session (`json-lines`, the fake arm) | 1 and 2 | **Seen.** `Actuators · 6` with moving values; Topology rows `20 Hz · drops not counted · <1 ms delay` and `Clocks: aligned`; `GET /bench/sessions` rows `clock {state: host, basis: wall, stamped_by: host, offset_ms: 0.0}`; adding the fake arm started no second session. The Actuators group window has no footer (its tiles carry state lines), so no clock word: the wireflow now says so.                                                                                                                                                                                                                                                                                                                              |
| 5.4  | A beside B (`lb06`, the Desk Arduino)                  | 2       | **Seen.** part-views `device_keys ["usb:port-5-1.2.3/0"]`; the Arduino went on with no restart confirm and no second session. Footer `50 Hz · 0 dropped · via usb:port-5-1.2.3/0 · clock ok`; the newest plotted point 50 ms behind now; `GET /bench/device-recent?device_id=usb:port-5-1.2.3/0` this year's times; the row `{state: aligned, basis: since_boot, stamped_by: device, method: arrival_min}`; `Clocks: aligned · 1 since boot · zero at 18:04:01 · ±0.1 ms`. Two sessions, one axis. In pass 1 the Arduino part did not resolve (setup below), so A showed only as an unresolved device, at the present (device-recent, Topology).                                                                              |
| 5.5  | The wrap, the restart, a recording                     | 2       | **Seen.** `· 1 wrap` at A + 30.6 s with no gap in the trace (largest step 20 ms); at 60 s REST read `estimating` at 19:16:06.593 and `aligned` at .857 with `resets: 1`; the clocks line `zero at 19:16:03 · ±0.1 ms · 1 wrap · 1 reset`. The run `2e4ff6f7` (both sessions): `schema_version: 2`; A's packets carry `producer_at` 01:11:13.77 to 01:11:34.95 (before the wrap), then 00:00:00 to 00:00:29.98, then 00:00:03 to 00:00:10.6 (after the restart), all on 1970-01-01, their timestamps today; B's packets carry none; clock rows A `{since_boot, device, arrival_min, modulus_us: null, wraps: 1, resets: 1}` with two segments, B six `{wall, host, offset_us: 0}`. The run view opened (it decodes version 2). |
| 5.6  | C, the stall capture unmodified                        | 1       | **Seen.** Values at the present after a hold of about 0.55 s; `Clocks: aligned · 6 recorded`; each row `{state: aligned, basis: recorded, stamped_by: device, offset_ms: 2239938007.9}` (25 d 22 h, 2026-10-25 to now), `dropped 0`, `out_of_order 0`; the stall `tracking_error_stall` raised at C + 6.3 s with its evidence on today's axis, and the other findings (rail sag, time to limit, temperature trend, frozen sensor) on today's axis.                                                                                                                                                                                                                                                                            |
| 5.7  | The honesty check on the real port                     | 1       | **Seen.** `lsof` empty before; `Restart the board to listen?` confirmed (decision 15); the API held the port (`python 375940 ... /dev/ttyUSB0`); for 24 s `counts {ingested: 0}`, `links: []`, the window `no data yet` with no clock word, Data check `Nothing has arrived yet, so nothing can be checked.`, no Topology window; taking it off ended the session and freed the port.                                                                                                                                                                                                                                                                                                                                         |

`lsof /dev/ttyUSB0` was empty before and during every replay of both passes.

## What differed from the plan, and why

1. **The Arduino part did not resolve in pass 1.** Its part had no `external_ref` in `solus_bench`. Cause, in onboarding, not P3: a part assigned to a bus row by hand (the CONFIG editor's `PUT /hardware/entities/{id}/config`, which is how a silent board is given a driver) never gets `external_ref = <device ref>/<address>`; only `bind_detected` (`hardware/detect.py`, for a detected protocol) writes it. So the board's packets could never land on its part. Reported, not fixed (the Hardware page and onboarding are out of this branch).
2. **`estimating` is not seen on screen.** During a source's first hold nothing of it is placed or counted, so it has no link row: its window reads `no data yet` and Topology lists nothing for it. After a reset the row reads `estimating` for about 0.3 s, and the page re-reads sessions every 5 s, so it was seen on REST only. The wireflow (section 6) now says this.
3. **A recording stops at 10,000 packets.** With B (120 packets a second) and A (50) the run reached `MAX_PACKETS` at A + 67.8 s and saved itself `truncated` ("The recording reached its size limit and was saved."), so Stop at 75 s was not pressed; everything step 5.5 names is inside the run. This is the manifest cap P4 removes (decision 21).
4. **Plan expectations corrected:** device-recent is keyed `usb:port-5-1.2.3/0` (part routing appends the bus address); a finding tag is the next free F number in the bench's live scope (the stall read `F25`, not `F1`); the Actuators group window has no footer; ruling 6: after the reset A's clock row reads `modulus_us: null` (the second segment saw no wrap).
5. **Not P3, seen in passing:** B's host-stamped arrivals paused up to 243 ms while A's placed packets never gapped more than 20.1 ms; right after the add the Arduino's footer read `15 Hz` while its rate filled, then `50 Hz`.

## Model calls

All scripted (every new line of the launcher's `calls.jsonl` is the scripted reply; no real call): pass 1, 134 to 157 (23: the bench notices and the once-a-minute finding narration); pass 2, 157 to 179 (22).

## Setup done outside the product, to disclose

- **The Arduino part's binding** (before pass 2): one SQL update on `solus_bench` gave the part "Arduino board" (`01a1f22c-8550-...`) `external_ref = usb:port-5-1.2.3/0` and `attrs.device_ref`, `attrs.address`, exactly what `bind_detected` writes for a detected board (item 1 above).
- B's 24 `outside_baseline_band` findings (raised against an older baseline in the copy) were dismissed before step 5.6 so C's findings stood alone.
- The captures A and B were generated into the replay root; they are not committed.

## After the last fix round (API on `4c50e6be`, 20:41 to 20:44, REST only, by the orchestrator)

The review rounds after pass 2 changed the clock's edge cases (a restart at a host step, a wall source across a step, holds per brain on the monotonic clock, stale host stamps). The main path was checked again on the final code with the since-boot capture A alone (`POST /bench/sessions`, `replay`, `serial_lb06_since_boot.json`, `lb06`, the Desk Arduino), its row read every 0.15 s around the events:

- A + 0.4 s: no row (the first hold); A + 0.8 s: `{resolved: true, state: aligned, basis: since_boot, stamped_by: device, method: arrival_min, delay_ms: 0.153, dropped: 0, out_of_order: 0}`.
- A + 33 s: `wraps: 1`, still aligned, `dropped: 0`.
- A + 60.05 s to 60.35 s: `state: estimating`, `method: null`, `delay_ms: null`, `resets: 1`; A + 60.5 s: `aligned` again (`delay_ms 0.12`), `dropped: 0`, `out_of_order: 0` to the end.
- `GET /bench/device-recent?device_id=usb:port-5-1.2.3/0`: the device resolved to the Arduino board part, points stamped `2026-11-20T01:42:46Z` (today, 20:42 local).
- `lsof /dev/ttyUSB0` empty before and after; the session stopped (`ended`). No model call (`calls.jsonl` 179 before; nothing about this run calls a model).
