# Cowork QA — Grouped activity feed (SOLUSDEV-330)

Spec: `docs/wireflows/activity-feed.md` § "Grouped feed — SOLUSDEV-330"; API: `docs/api/solus.md` §9 (`sync.failed`).

## Setup

- [ ] Signed in to the desktop app with a project that has at least two connected sources
      (e.g. a Local folder + KiCad) that have synced repeatedly, and a team with ≥1 teammate event.
- [ ] Optional for failure paths: an Onshape (or GitHub) source whose next sync will fail
      (revoke its token in the provider, or hit its rate limit).

## 1. Home → team column (`TEAM ACTIVITY`)

| # | Step | Expected | Pass/Fail |
|---|------|----------|-----------|
| 1.1 | Open Home with a team selected | Repeated syncs show as ONE line per source: logo, source name, "synced N times · nothing new", time range | |
| 1.2 | Look for "Someone" or "sync: completed" | Neither appears anywhere | |
| 1.3 | A source whose runs report item errors | Its run line shows "K runs reported item errors" in amber | |
| 1.4 | Click "Load older activity" | Older runs MERGE into the existing lines (counts grow) rather than adding duplicates | |
| 1.5 | A teammate event (invite, project created) | Shows avatar + name + sentence, between sync lines in time order | |

## 2. Project page (`PROJECT ACTIVITY`)

| # | Step | Expected | Pass/Fail |
|---|------|----------|-----------|
| 2.1 | Open a project from Home | Header shows N EVENTS (server total) and the All/Changes/Syncs/Team filter | |
| 2.2 | Summary strip | LAST CHANGE names a source + first count (or "None in loaded events"); SYNCS shows runs and "found nothing new"; NEEDS ATTENTION shows "No failed syncs" or the failing source + reason | |
| 2.3 | Day headers | Items sit under TODAY / YESTERDAY / a short date | |
| 2.4 | Click Changes | Only syncs that moved the graph and failures remain | |
| 2.5 | Click Team | Only people/team events remain; with none → "Nothing matches this filter in the loaded events." | |
| 2.6 | Click Load more | Footer count grows ("Showing X of N"); runs merge | |
| 2.7 | Window wide enough for the side column | Feed in the 340px column: no domain chips/sparklines, nothing overflows | |
| 2.8 | Make a real change in a source (edit a schematic / add a file), let it sync | A change line appears with "+N entities" etc. in green / "−N relations" in red | |

## 3. Failed syncs (`sync.failed`)

| # | Step | Expected | Pass/Fail |
|---|------|----------|-----------|
| 3.1 | Trigger a failing sync (revoked token / rate limit) | A "sync failed" line (amber) with the provider's reason appears | |
| 3.2 | Let it fail again with the same reason | The same line reads "sync failed ×2" | |
| 3.3 | Project summary | NEEDS ATTENTION names that source | |
| 3.4 | Fix the source and sync successfully | NEEDS ATTENTION returns to "No failed syncs"; the failure line stays in history | |
| 3.5 | Inspect the failure reason | No tokens, file paths or stack traces — only the provider's user-facing message or "sync failed" | |

## 4. Edge cases

- [ ] Project with no activity → "No activity yet." and no summary strip/filter.
- [ ] API offline → "Couldn't load this project's activity. Try again in a moment."
- [ ] Two sources with the same name → two separate lines (one per source), not merged.
- [ ] A team member who cannot see a project never sees its sync lines (team scoping unchanged).
