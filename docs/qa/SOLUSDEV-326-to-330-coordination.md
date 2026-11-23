# SOLUSDEV-326 to SOLUSDEV-330: shared files and the prompt budget

From the SOLUSDEV-326 (robot onboarding) branch, for SOLUSDEV-330 (Live Bench), which merges second. First drafted at P7 start (2026-11-21) and never relayed; updated at P10
(2026-11-22) to the code as built. The merge order is decided; the file table is a proposal for 330.

## Merge order (decided by the user, 2026-11-22)

1. 326 P1–P6 (merge request !89): already on main (`63735f6a`, squash-merged).
2. 326 P7–P10 in their own merge request, next.
3. 330 rebases over both, using the merged rebase list in the completion report ("Whole ticket"),
   and re-measures the prompt budget (below).

## Prompt budget

`FIXED_PROMPT_TOKENS` in `packages/api/src/solus_api/agent/turn_limits.py` is pinned at **22,000**
on 326 (raised from 21,000 in P7). Measured on 326: 21,501 with `SOLUS_HARDWARE_BUS_WRITES=1`, 20,779
without. 330 measured 20,987 at the 21,000 pin before 326's P7–P9. The second branch to merge
(330) re-measures with the opt-in on and re-pins to the next 1,000 if over, stating the number. 326's
guidance lives in tool descriptions; it does not add to `agent/prompt.py`'s hardware note in P7–P9.

## Files both branches are likely to touch (326's changes since main)

| File                                               | What 326 changed                                                                                                                                                                           | Proposal                                                             |
| -------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ | -------------------------------------------------------------------- |
| `packages/api/src/solus_api/livebench/sessions.py` | a `SerialPurpose` value `bus_operation` and its held-by words (P7)                                                                                                                         | 330 takes them at its merge                                          |
| `livebench/src/livebench/plugins/feetech/*`        | bus ops and write rules (P7); motion ops, the three motion registers, one lock shared by the packet source and motion, `MOTION_PORTS` registration (P8)                                    | 330 says which Feetech lines it edits, if any                        |
| `packages/api/src/solus_api/agent/cards.py`        | slot order: a running routine row, then a guided step, then the oldest card                                                                                                                | OK with 330's bench cards in the slot?                               |
| `packages/api/src/solus_api/main.py`               | guided and routine lifecycles (orphan expiry, `end_all` on shutdown before sessions close), the findings fan-out on each session's `on_raised`, the routine host on `app.state`            | merge both                                                           |
| `apps/desktop/src/renderer/src/features/bench/`    | `RoutineStop.tsx` on the Live Bench header; `DeviceBenchView.tsx` and `BenchScreen.tsx` pass the sessions' robot ids; `MappingReview.tsx` knows the `usb_video` prefix                     | 330 keeps the Stop wherever its header ends up                       |
| `apps/desktop/.../sol/solChatStore.ts`             | none in P7–P9 (the step-card resume rule lives in `features/hardware/cardDecision.ts`)                                                                                                     | none                                                                 |
| Cameras                                            | identity kind `usb_video`, device ref `uvc:<serial>` or `uvc:port-<usb path>`, five channels (frame, frame_rate, brightness, frame_signature, scene_change); no camera node is ever opened | 330's test camera would move from a `usb_serial` pose to `uvc:` refs |
| `packages/api/src/solus_api/agent/turn_limits.py`  | the 22,000 pin                                                                                                                                                                             | as above                                                             |

The completion report's "Whole ticket" part has the full Live Bench rebase list.
