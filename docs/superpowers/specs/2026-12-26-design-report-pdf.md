# `/report`: a design report PDF (SOLUSDEV-341)

Status: proposed 2026-12-26, waiting for approval. A sample made from the real `bme280-qwiic` board was shown with it.

## Intent

The user finishes a KiCad design with SOL and wants one document that shows it and proves it: the picture, the schematic, the simulation, the checks, and what a manufacturer needs. Typing `/report` in SOL makes it, opens it in the same pop-up as the 3D board, and lets them save or print it.

**Goals**

- Every number comes from KiCad or from the simulator. No model call and no credits.
- A missing fact reads "Not set". It is never filled in.
- The PDF is sharp at any zoom and prints correctly in black and white.

**Not goals**

- Replacing Gerber, drill or IPC-2581 files. Those are what a factory builds from. The report describes them.
- Claiming compliance with a standard.
- A summary written by SOL.

## Industry format

There is no single standard for a design review report. Manufacturing drawings do have one: the IPC-2610 series, with IPC-2614 for board fabrication. We follow common practice in what the drawings contain: outline and dimensions, drill table, layer stack, notes, assembly drawing, parts list, and a title block on every sheet. We have not bought or read the standard's own text, so the report never says "IPC compliant".

## Decided by the user

| Question | Answer |
| --- | --- |
| Reader | Both: design review first, manufacturing second |
| Made by | The Solus server, with ReportLab |
| Text | Facts only |
| Branch | Stays in SOLUSDEV-341 |

## Approaches considered

| Approach | Trade-off | Outcome |
| --- | --- | --- |
| Server builds the PDF | Sharp drawings, kept with the chat. Adds ReportLab | Chosen |
| Desktop prints a page to PDF | No new server library. The schematic becomes a picture and the file must be uploaded | Not chosen |

## The pages

US Letter, landscape. Header: the Solus mark, the design name, the part, then the four-colour rule. Footer: a title block with design, sheet title, revision, date, units, source, and sheet number.

| Sheet | Part | Holds |
| --- | --- | --- |
| 1 Design report | A | Angled 3D view, each check's result, board facts |
| 2 Schematic | A | Every sheet of the schematic, one page each |
| 3 Board | A | Top and bottom 3D views |
| 4 Circuit simulation | A | Charts, limits, how it was run, what was not simulated |
| 5 Rule checks | A | Each ERC and DRC finding, counts, what the report does not check |
| 6 Parts list | B | Quantity, references, value, footprint, manufacturer, part number |
| 7 Fabrication drawing | B | Outline with overall size, drill marks and table, layer stack, notes |
| 8 Assembly drawing | B | Part outlines with references, position table |

A long table continues on another page. A part that cannot be made keeps its sheet and says why, for example "No simulation has been run on this design". A design with no board gets sheets 1, 2, 4, 5 and 6.

A warning is never shown as a pass. The cover has no overall verdict.

## How it works

```
/report ─► pick the design ─► POST …/design-reports (progress stream)
             server asks the user's own companion for, one at a time:
               checks (ERC, DRC) · simulation with samples · 3 board pictures · drawings and facts
             server lays out the PDF ─► stored as a chat file ─► card in the chat, pop-up opens
```

1. **Command.** The composer shows `/report` when the text starts with `/`. Enter runs it. It is handled by Solus code and never reaches the model.
2. **Which design.** The server lists the KiCad projects in the linked folder. One: it is used. Several: the pop-up asks, with the last simulated design first.
3. **Exports.** Existing tools give ERC, DRC and the simulation. `render_board` gains `view: isometric, top or bottom`. One new read-only tool, `kicad.export_design_drawings`, returns the facts as JSON and one vector PDF with the schematic sheets and the assembly drawing. Exports run one at a time, each on its own private copy: two `kicad-cli` runs on one copy failed on the project's lock when tried.
4. **Simulation.** The last test bench runs again on the saved files. The bench lives in the companion's memory, so after an app restart the sheet says no simulation is available until SOL runs one. Trial values are never used.
5. **Layout.** `packages/api/src/solus_api/reports/` draws the pages with ReportLab. KiCad's vector pages are placed with pypdfium2, already installed. Charts are redrawn as vectors from the samples.
6. **Storage.** A chat file kept for 60 days, as chat pictures are. "File" keeps it for good in `.solus`. The chat keeps the card, so the report reopens after a restart.
7. **Pop-up.** The same dialog as the board viewer, with page thumbnails, zoom, **Save**, **Print** and Close. Pages are drawn by `pdfjs-dist` inside the app.
8. **Save and print.** Save uses the system's save dialog. Print uses the system's print dialog. Both run in the main process, accept only bytes that start `%PDF-` within the size limit, and only from Solus's own window.

## Limits and failures

- PDF at most 8 MiB (the store's limit). Pictures shrink first. Schematics over 40 sheets are refused with a clear message.
- One report at a time per person, and 10 an hour.
- No companion or no KiCad: a plain message says which. The report reads the files as last saved, so unsaved KiCad edits are not in it. It records a hash of the files it read. If they change while it is being made, it stops and says so.
- Closing the pop-up during the work cancels it.

## Security

- Viewer role or above, scoped to the project, and only the caller's own companion.
- Everything from the design (names, values, notes) is untrusted: drawn as plain text, length-bounded, never read as ReportLab markup.
- KiCad's PDF is checked and placed as drawings only, so links and scripts in it are dropped.
- No new network access. The reader's worker ships inside the app. The page policy is not loosened.
- One event, `design_report.created`, holds counts and results, never design content.

## Needs approval with this design

1. **ADR-049: Design report PDF.** "`/report` builds a design report on the server from read-only exports run by the user's own companion. It makes no model call. Every value comes from KiCad or the simulator, and a missing value is shown as not set. The report describes the design and never claims compliance with an IPC standard. It does not replace fabrication files."
2. **Allowlist.** Add `kicad.export_design_drawings` with no confirmation card (read-only), a `returns_document` flag for it, and the `view` option on `render_board`. Both reviewers' sign-offs then cover this too.
3. **Libraries.** ReportLab 5.1.x (BSD) on the server. 5.2 needs Pillow 13, which this project holds back. `pdfjs-dist` (Apache-2.0) in the desktop app.
4. **Fonts.** The full IBM Plex Sans and Mono files (SIL Open Font License), downloaded from IBM's GitHub releases. The copies in the repository are web-only and Latin-only, so Ω would be missing.

## Tests

- Tool: real KiCad exports, a board-less project, a multi-sheet schematic, a two-sided board, hostile text and paths, design never written.
- Server: golden facts per page, "not set" values, warnings never shown as passes, team isolation, limits, cancel, changed files, no model call.
- Desktop: the command, design picker, progress, viewer, save and print through the gated channels.
- Live: `/report` on the real sensor board in the app, then save, reopen the file, and open the print dialog.

## Left to the builder

Module split, exact spacing, thumbnail size, and wording of progress lines. If printing a PDF directly from Electron proves unreliable, pages are printed as 300 dpi images; the saved PDF is unaffected.
