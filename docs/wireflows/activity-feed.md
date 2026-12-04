# Wireflow — Activity Feed Preview & View-All Dialog (SOLUSDEV-233)

Covers the two activity surfaces on the workspace shell. Until a fuller
home/team wireflow lands, this document is the plan of record for the activity
feed UI; `docs/api/API.md §5` remains the route map for the screens hosting it.

## Surfaces

1. **Home — `TEAM ACTIVITY` panel** (left column under the project grid, beside
   `MEMBERS`; SOLUSDEV-244 / HOME H5 moved it here from the retired Team
   screen). Single-team feed with actor avatars and names.
2. **Home screen — per-project cards** (SOLUSDEV-242, `home.md`). Each
   project card previews up to 2 of ITS OWN rows from one fetch of the active
   team's feed, and `All activity →` opens `ActivityModal` server-filtered by
   `?project_id=` with `Load more`. The merged cross-team panel is gone.

## Panel behavior (both surfaces)

- The panel renders at most **6 rows** (`ACTIVITY_PREVIEW_COUNT`), newest first.
- When the server-reported total exceeds 6, the panel footer shows an
  accent-colored text button: **`View all activity (N) →`**, where N is
  `meta.total` from `GET /teams/{team_id}/activity` (summed across teams on
  Home). No button when the feed fits.
- Empty state copy is unchanged ("No activity yet…" / "Nothing yet.").

## View-all dialog (shared `ActivityModal`)

Flow: click `View all activity (N)` → centered modal (560px card, dim
backdrop) → review feed → close via ✕, click-out.

- Header: `ALL ACTIVITY` + `N EVENTS` + close (✕).
- Body: every loaded row, newest first, in a scroll region capped at 60vh.
  - Team: avatar + **actor name** + humanized event text + relative time.
  - Home: humanized event text + relative time (cross-team, no roster).
- **Team only**: a `Load more` button at the bottom while the server reports
  `has_next`; it appends the next cursor page (50/page) and disables itself
  with `Loading…` while in flight. A failed page keeps the current feed.
- **Home**: no Load more — the merged feed is fetched at up to 50 rows per
  team; the dialog shows everything loaded. When the total exceeds the loaded
  rows and no paging is offered, a muted footer states
  "Showing the most recent X of N events." (feed honesty — the activity feed
  is the team's audit surface, silent truncation is not acceptable).

## Motion

All modal chrome shares one entrance: the backdrop fades in (~160ms) and the
card pops in with a small rise + scale (~220ms) — `ModalShell`, so every dialog
(Invite, New team/project, Join, Delete confirm, Activity) behaves identically.
Anchored popups (notifications popover, project switcher, row menus) slide down
~4px while fading (~160ms); the toast slides in from the right. Transform and
opacity only; every animation is disabled under `prefers-reduced-motion`.
Closing unmounts immediately (no exit choreography).

## Failure / edge paths

- Offline / unreachable API: panels render their honest offline states;
  no preview, no button, no dialog (unchanged behavior).
- Feed of exactly 6 or fewer: no view-all button.
- `meta.total` missing (older server): the client falls back to the loaded
  row count, so the button count never fabricates.

## Live refresh — SOLUSDEV-312

Both surfaces refresh their first page quietly when the account event stream
(`GET /users/me/events`) reports `team.activity` for the team, and on every
stream `ready` (connect/reconnect). No toast, no motion beyond the existing row
insertion; "Load more" state is preserved and never silently truncated.

## Grouped feed — SOLUSDEV-330

Watched sources sync hundreds of times a day, so every activity surface (Home team column,
`TEAM ACTIVITY` panel + `ActivityModal`, and the project page's `PROJECT ACTIVITY`) renders
**feed items**, not raw rows (`features/team/activityItems.ts`, pure):

- **Idle run** — one source's back-to-back `sync.completed` rows that moved nothing collapse
  to one line: `<source> synced N times · nothing new`, time range `oldest – newest`. Runs
  that only reported item errors stay in the run and add `K runs reported item errors` (warn).
- **Change** — a sync that moved the graph shows `+N entities · N updated · +N relations ·
  −N relations` (mono, ok/err tones). Back-to-back identical changes from one source read
  `synced N times · same change each run`.
- **Failure** — `sync.failed` rows (API: solus.md §9) show `sync failed` (warn) with the
  sanitized reason; repeats with the same code read `sync failed ×N`.
- A run ends when **that same source** does something different; team events pass through.
- Syncs are attributed to the **source** (provider logo + name; Home reads each project's
  sources once and shares the lookup), else by domain (`Code source`, `CAD source`…) —
  never "Someone".
- Previews (`ACTIVITY_PREVIEW_COUNT`) count items, not rows; `N EVENTS` stays the server total.

Project page only:

- Header: `PROJECT ACTIVITY` · `N EVENTS` · filter `All | Changes | Syncs | Team`
  (Changes = changes + failures; Syncs = every sync item; Team = non-sync events). A filter
  with no match says "Nothing matches this filter in the loaded events."
- Summary strip over the **loaded rows only** (feed honesty): `LAST CHANGE`, `SYNCS`
  (runs / found nothing new), `NEEDS ATTENTION` (sources whose latest loaded outcome is a
  failure; otherwise "No failed syncs").
- Items sit under day headers (`TODAY`, `YESTERDAY`, `NOV 24`, local time).
- Footer: `Load more` while the server has more, and "Showing X of N · repeated syncs with
  no changes are grouped". In the 340px side column the domain chip and run sparkline drop.
