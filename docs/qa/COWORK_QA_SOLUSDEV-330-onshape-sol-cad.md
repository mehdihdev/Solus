# Cowork QA — SOLUSDEV-330: Onshape connection fixes and SOL CAD tools

Branch: `SOLUSDEV-330-onshape-fs-mcp-resource`. Mark each row **pass** or **fail** with a note.

## Setup

- Solus desktop running via `pnpm dev:all` (started from your own Terminal window).
- A Solus account with a project (e.g. "lerobot so101") and a connected Onshape account.
- That Onshape account must own at least one Part Studio with a part whose name you know
  (e.g. a gripper finger), placed in an assembly.
- For FeatureScript rows: the Onshape account can subscribe to **Onshape Labs FeatureScript
  MCP** in the Onshape App Store (free).
- Expect each Onshape action to spend a few calls from the account's yearly allowance; the
  Connected accounts page shows the running count.

## 1. FeatureScript connection

| #   | Step                                                                                                                                                                                                           | Expected                                                                                                                                                                                                                                          | Pass/Fail |
| --- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | --------- |
| 1.1 | Home → Account → Connected accounts → Mechanical. On the Onshape account, with the FeatureScript app **not** subscribed, click **Continue FeatureScript setup** and finish the Onshape sign-in in the browser. | Sign-in completes. No "This resource identifier has been retired" error. The row then says the account is signed in but not subscribed to the FeatureScript app, with a link to the subscription page. It does **not** say "FeatureScript ready". |           |
| 1.2 | Subscribe to Onshape Labs FeatureScript MCP in the App Store, return, and run the FeatureScript setup or check again (sign in again if asked).                                                                 | Row shows **FeatureScript ready**.                                                                                                                                                                                                                |           |
| 1.3 | Click **Revoke** on the Onshape account, then reconnect and set up FeatureScript again.                                                                                                                        | Works first time; no stale-grant error.                                                                                                                                                                                                           |           |

## 2. Editing tracked documents

| #   | Step                                                                                                                      | Expected                                                                                                                                                                               | Pass/Fail |
| --- | ------------------------------------------------------------------------------------------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | --------- |
| 2.1 | On the project's Onshape row click **Edit documents**, tick one more document, **Save changes** while no sync is running. | Modal closes; row count goes up by one; a sync starts.                                                                                                                                 |           |
| 2.2 | Click **Sync now**, then immediately open **Edit documents**, tick another document and save.                             | Modal closes as saved. No "Could not save the selection" message. After the running sync ends, a second sync starts on its own within about two minutes and includes the new document. |           |
| 2.3 | Edge: open **Edit documents** while offline (disconnect network), save.                                                   | "Could not save the selection…" appears; nothing changes.                                                                                                                              |           |
| 2.4 | Edge: if the sync after saving fails to start for another reason (e.g. API stopped right after save).                     | Message says the selection was saved but the sync did not start, and suggests **Sync now**.                                                                                            |           |

## 3. Rate-limited Onshape

| #   | Step                                                                                                                 | Expected                                                                                     | Pass/Fail |
| --- | -------------------------------------------------------------------------------------------------------------------- | -------------------------------------------------------------------------------------------- | --------- |
| 3.1 | When the Onshape row shows "Onshape requested a longer wait; try again later", ask SOL: "List my Onshape documents." | SOL either lists them or reports a rate limit. It must **not** say Onshape is not connected. |           |
| 3.2 | Same state, FeatureScript ready: ask SOL to read the FeatureScript notes.                                            | SOL can still call FeatureScript tools.                                                      |           |

## 4. SOL adds a part to the model (the core flow)

| #    | Step                                                                                                                                   | Expected                                                                                                                                                                                                           | Pass/Fail |
| ---- | -------------------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ | --------- |
| 4.1  | New SOL chat on the project. Ask: "Add a round 18 mm × 0.5 mm pad to the inner flat face of <finger part name> in <Part Studio name>." | SOL uses `find_planar_faces` (one read) to choose a face; it does **not** page `inspect_assembly_geometry` repeatedly.                                                                                             |           |
| 4.2  | Approve the **create circle sketch** card.                                                                                             | Card names the document, Part Studio, face and circle in mm. After approval SOL continues **without** you sending another message.                                                                                 |           |
| 4.3  | Approve the **extrude new** card.                                                                                                      | Card says "NEW; creates a new part, merged into no existing part" and shows depth 0.5 mm. After approval SOL continues on its own; result lists a new part id. In Onshape, the Part Studio has a new part.         |           |
| 4.4  | Approve **insert part**, then a **face mate connector** card on the pad and on the finger.                                             | The pad instance appears in the assembly (at the origin until it is moved).                                                                                                                                        |           |
| 4.4a | Approve the **move instance** card (mode snap).                                                                                        | Card names the pad, "face to face … onto connector … on <finger>", origin before → after in mm, orientation, "mates on it", and how to undo. In Onshape the pad now sits on the finger face, outside the material. |           |
| 4.4b | Approve the **fastened mate** card.                                                                                                    | Result says pose preserved; dragging the finger in Onshape carries the pad with it.                                                                                                                                |           |
| 4.4c | Ask SOL to move both pads in one message and approve both move cards quickly.                                                          | One may come back "changed since it was shown" (the first move changed the assembly); SOL re-proposes it, and the re-proposed card applies. Nothing moves twice.                                                   |           |
| 4.4d | Ask SOL to nudge a pad "5 mm along X".                                                                                                 | A relative-mode card with exactly that translation; the pad moves 5 mm. A pad held by a mate shows the mate's name and "may hold it in place".                                                                     |           |
| 4.5  | Reject one card instead.                                                                                                               | SOL stops that action and does not resume as if it had run.                                                                                                                                                        |           |
| 4.6  | Ask SOL to use FeatureScript's `create_geometry`.                                                                                      | The approval card says it builds in a temporary branch of FeatureScript's **sandbox** document, not your model, and that the branch isn't kept.                                                                    |           |

## 5. SOL questions in the sidebar

| #   | Step                                                                                                                               | Expected                                                                                          | Pass/Fail |
| --- | ---------------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------- | --------- |
| 5.1 | Ask SOL something ambiguous enough that it asks you a question (e.g. "add a force sensor to my Onshape file" with no model named). | The question card shows its two answer buttons in the sidebar during the turn, without reloading. |           |
| 5.2 | Click one answer.                                                                                                                  | SOL continues with that answer.                                                                   |           |
| 5.3 | On the Hardware page, trigger a question.                                                                                          | The card appears in the page's card slot, not duplicated in the sidebar.                          |           |

## 6. Cross-checks

| #   | Step                                                                      | Expected                                                                                             | Pass/Fail |
| --- | ------------------------------------------------------------------------- | ---------------------------------------------------------------------------------------------------- | --------- |
| 6.1 | A second team member without access to the project opens the project URL. | No Onshape data or cards are visible.                                                                |           |
| 6.2 | Revoke the Onshape account, then ask SOL to add a part.                   | SOL reports Onshape isn't connected; no card is created.                                             |           |
| 6.3 | Connected accounts after the flows above.                                 | The yearly call estimate went up by a plausible amount (tens of calls, not hundreds, for section 4). |           |
