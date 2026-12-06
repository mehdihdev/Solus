# Onshape design plans — SOLUSDEV-331 (Onshape half)

Tool contract for SOL designing in **Onshape** from the same `DesignPlan` FreeCAD uses. Governing
docs: ADR-046 (a design plan is one action), ADR-047 (Onshape design plans), ADR-045.5 (geometry
selectors), ADR-037/038 (the Onshape mirror and its stored STEP exports), SOLUSDEV-167 (the call
meter); `docs/api/freecad-development.md` sections 3, 6, 8 and 9 (the plan, rows, errors and
fingerprints this file reuses); `docs/contracts/action-gate.md`.

These are **native API tools** (`solus_api.agent.tools.onshape_tools`), not an MCP fork. No HTTP
route is added. A change here is a tier-1 amendment (ADR-032), called out in the completion report.

## 1. Conventions

- Everything in `docs/api/freecad-development.md` section 1 applies: millimetres and degrees,
  finite JSON numbers, unknown fields rejected, plan strings are inert data, fixed error texts.
- **Frame.** Onshape Part Studio world frame, Z up, millimetres in the plan; the compiler converts
  to metres for Onshape. The plan planes map to Onshape's default planes:

  | Plan plane | Onshape plane | Sketch x axis | Sketch y axis | Normal |
  | ---------- | ------------- | ------------- | ------------- | ------ |
  | `XY`       | Top           | +X            | +Y            | +Z     |
  | `XZ`       | Front         | +X            | +Z            | −Y     |
  | `YZ`       | Right         | +Y            | +Z            | +X     |

  The OpenCascade engine (section 4) uses exactly these frames, so a plan previews where it
  builds. `offset_mm` moves the sketch plane along the normal. A test pins every row of this
  table against a live Part Studio (T9); until then it is the documented intent.

- **Target.** An Onshape plan edits one existing Part Studio (`element_id`) and, for assembly ops,
  one existing Assembly (`assembly_id`) in the same document and workspace. `plan.document` is a
  display name only for Onshape. Creating documents or elements is out of scope.

## 2. Tool surface

| Tool                             | Kind                                   | Confirmation | Onshape calls                                   |
| -------------------------------- | -------------------------------------- | ------------ | ----------------------------------------------- |
| `onshape.inspect_part_studio`    | read (local OpenCascade on the export) | no           | 1 (microversion); +export fetch when stale (≈5) |
| `onshape.build_design`           | write, dry-run capable                 | **yes**      | dry run 1; build ≈ features + 4 (section 6)     |
| `design.dry_run` (Solus builtin) | read, forces `dry_run`                 | no           | as the wrapped tool's dry run                   |

### `onshape.inspect_part_studio` (read)

Input: `{document_id, workspace_id, element_id, part_names?}` (24-hex Onshape ids, the same
validation as the existing Onshape tools; the document must be one the project tracks).
`part_names` (optional, 1-8 strings of 1-64 characters) describes only the parts whose name
contains one of them, case-insensitive; the output then adds `unmatched` (the count left out).

Reads the current workspace microversion (1 call), then the stored STEP export of that element at
that microversion (`read_stored_export`, no call). With no export at that microversion it fetches
one through the metered connector (ADR-047.2) and stores it. Output, at most 16 000 characters:

```json
{
  "microversion": "<id>",
  "previewed_locally": true,
  "parts": [
    {
      "name": "Wrist_Roll",
      "volume_mm3": 10234.5,
      "bbox_mm": { "min": [0, 0, 0], "max": [40, 30, 12] },
      "features": [
        {
          "kind": "hole",
          "diameter_mm": 3.2,
          "axis": [0, 0, 1],
          "center": [10, 5, 12],
          "depth_mm": 12
        },
        {
          "kind": "hex_recess",
          "across_flats_mm": 5.5,
          "axis": [0, 0, 1],
          "center": [10, 5, 0]
        }
      ],
      "planar_faces": [
        { "normal": [0, 0, 1], "point": [20, 15, 12], "area_mm2": 1200.0 }
      ]
    }
  ]
}
```

Features come first, then the planar faces (largest first, at most 24 per part). Part names are
untrusted data (ingested text, CLAUDE.md section 7), escaped and length-bounded.

A Part Studio too large for the cap (the SO-101 gripper studio has 103 parts) is cut short:
`truncated: true`, and the parts not described are named, as many as fit, in `omitted_parts`
with `omitted_count` and a fixed `next` hint to call again with `part_names`. Filters that match
nothing return `parts: []` and the names in `omitted_parts`.

### `onshape.build_design` (write, dry-run capable, confirmation required)

Input:

```json
{
  "document_id": "<24 hex>",
  "workspace_id": "<24 hex>",
  "element_id": "<24 hex Part Studio>",
  "assembly_id": "<24 hex Assembly, only with insert/mate ops>",
  "plan": { "...DesignPlan..." },
  "expected_microversion": "<id from the dry run>",
  "dry_run": false
}
```

`expected_microversion` is required on a real run and ignored on a dry run. Unknown fields are
`invalid_plan`.

**Dry run** (ADR-047.2): validates the plan and the Onshape op support (section 3), reads the
microversion (1 call), loads the stored exports of the Part Studio and, with assembly ops, the
Assembly, builds the plan with OpenCascade, and returns the FreeCAD dry-run shape
(`docs/api/freecad-development.md` `build_design`) with:

- `document`: `{name, exists: true, fingerprint}` where `fingerprint` is the microversion
  fingerprint (section 7), plus `microversion`.
- `rows` / `preview`: the plan rows (shared `rows.py`), then result rows, then two Onshape rows:
  `Previewed locally (OpenCascade); Onshape result checked after the build` and
  `Onshape API calls for this build: about N` (section 6).
- `metrics`: bounding box, volume, bodies, interference, exactly as FreeCAD. `sketches[].dof` is
  `null` (Onshape solves the sketch; section 4.2) and `fully_constrained` reports the local check.
- `warnings`: the FreeCAD vocabulary plus `sketch_not_checked:<id>` when a sketch's constraints
  could not be checked locally.

**Real run** (ADR-047.3–6, 9): re-validates, re-runs the local preview and requires identical
preview rows (the gate's `require_matching_preview`), reads the microversion and compares it with
`expected_microversion` (mismatch: `stale_plan`, nothing written), admits the call count on the
meter (`quota_insufficient`, nothing written), then posts the compiled features in order
(section 5). Output:

```json
{
  "dry_run": false,
  "plan_fingerprint": "<Fingerprint>",
  "document": {
    "name": "SO-101",
    "microversion_before": "<id>",
    "microversion_after": "<id>"
  },
  "built_ops": [
    { "id": "mount", "op": "pad", "status": "ok", "features": ["<feature id>"] }
  ],
  "parts": [
    { "body": "mount", "part_id": "<id>", "name": "Wrist camera mount" }
  ],
  "feature_states": { "ok": 7, "warning": 0, "error": 0 },
  "calls_used": 13
}
```

On a failed feature, every feature this build posted is deleted newest first and `op_failed` is
raised with `committed:false`. If a delete fails, `rollback_incomplete` is raised with the feature
ids that remain (Onshape ids only, never names), so SOL can tell the user exactly what to delete.

### `design.dry_run` (builtin, ADR-046.6)

Gains one optional field, `cad`: `"freecad"` or `"onshape"`, the live design tool to trial-build
with. Omitted with exactly one live design tool means that tool; omitted with two is
`invalid_plan` (`cad_required`). The advertised schema still has no `dry_run`. Onshape's target
fields (`document_id`, `workspace_id`, `element_id`, `assembly_id`) pass through.

## 3. The plan in Onshape

The plan is `solus_contracts.design` (ADR-047.7; moved verbatim from the FreeCAD fork, which now
imports it: the fork launcher adds the contract to its path and the add-on build copies it in). Each CAD tool declares the ops it supports; an unsupported op is `invalid_plan`
with issue `unsupported_op` at `ops[i].op`, before anything else runs.

| Op            | FreeCAD | Onshape | Onshape compilation (section 5)                                                                                                       |
| ------------- | ------- | ------- | ------------------------------------------------------------------------------------------------------------------------------------- |
| `body`        | yes     | yes     | new: no feature (the first pad creates the part, then it is renamed); `existing:true` names exactly one part in the Part Studio       |
| `import_step` | yes     | no      | —                                                                                                                                     |
| `sketch`      | yes     | yes     | `BTMSketch-151` on a default plane (offset: a construction plane feature) or a face query                                             |
| `pad`         | yes     | yes     | `extrude` NEW (first solid of a new body) or ADD scoped to the body's part                                                            |
| `pocket`      | yes     | yes     | `extrude` REMOVE scoped to the body's part, BLIND or THROUGH_ALL                                                                      |
| `hole`        | yes     | yes     | a circle sketch on the hole's frame plane, then extrude REMOVE (blind or through all); a counterbore adds a concentric extrude REMOVE |
| `fillet`      | yes     | yes     | `fillet` over edge queries                                                                                                            |
| `chamfer`     | yes     | yes     | `chamfer` (equal distance) over edge queries                                                                                          |
| `place`       | yes     | no      | — (sketch on a face places geometry; assemblies use `mate`)                                                                           |
| `save`        | yes     | no      | — (Onshape saves every change)                                                                                                        |
| `insert`      | no      | yes     | assembly instance of a plan body's part (or an existing part)                                                                         |
| `mate`        | no      | yes     | move the moving instance, then a mate between two implicit mate connectors                                                            |

### 3.1 New assembly ops (ADR-047.8)

`insert`:

| Field   | Type   | Rule                                        |
| ------- | ------ | ------------------------------------------- |
| `id`    | Id     | unique                                      |
| `op`    | const  | `"insert"`                                  |
| `body`  | Ref    | an earlier `body` op (new or existing part) |
| `label` | string | optional, display only                      |

`mate`:

| Field       | Type     | Rule                                                                                                             |
| ----------- | -------- | ---------------------------------------------------------------------------------------------------------------- |
| `id`        | Id       | unique                                                                                                           |
| `op`        | const    | `"mate"`                                                                                                         |
| `kind`      | enum     | `fastened`, `revolute`, `slider`, `cylindrical`, `planar`                                                        |
| `moving`    | MateSide | `{instance: Ref to an earlier insert, face: FaceSelector}`; this instance is moved                               |
| `fixed`     | MateSide | `{instance: Ref to an earlier insert}` or `{part: name of an existing assembly part}` (exactly one), plus `face` |
| `offset_mm` | number   | optional, −2000..2000, default 0: gap along the fixed face's normal                                              |
| `label`     | string   | optional                                                                                                         |

A side naming both or neither of `instance` and `part` is `conflicting_fields` / `missing_field`;
a mate of an instance to itself is `bad_value`. Mate selectors take no `of` (`unknown_field`).
Selectors in a `mate` are in the **assembly** frame as previewed (each instance's part geometry
under its current transform). Alignment: the moving face's outward normal is turned to oppose the
fixed face's normal and the face points (each selector's resolved point) are made coincident, then
`offset_mm` is applied along the fixed normal. `revolute` and `cylindrical` need circular faces
instead of planar ones: their selectors resolve to the nearest **cylindrical** face whose axis is
within 5 degrees of `normal`, and the axes are made coaxial. Assembly ops come after every part op
(`invalid_plan` `assembly_op_order` otherwise) and need `assembly_id` (`missing_field`).

Rows: `Insert "Mount" into the assembly`, `Fasten "Mount" face (normal 0 0 -1 near 0 0 0) to
"Wrist_Roll" face (normal 0 0 1 near 10 5 12)` (`Hinge`, `Slide`, `Cylindrical mate`,
`Planar mate` for the other kinds, `, gap 1 mm` when nonzero).

## 4. Local preview (OpenCascade, ADR-047.2)

`solus_api.design.occ` builds a plan on OCP shapes. Pure functions: plan + reference shapes in,
shapes + metrics out. No Onshape call, no network, no file write.

Both the inspection and the preview build run in their own spawn-started process per job
(`design/occ_process.py`, at most 2 at once per API process, 120 s from the job's own start),
never on the request's thread: OCC holds the GIL, and on the 103-part SO-101 gripper studio a
thread froze the API's event loop long enough to fail its health check. A job that times out or
whose process crashes stops only that process (another caller's preview is untouched) and is
refused as `unavailable` ("the local preview did not finish"); nothing is built. Open: a per-team
cap, so one team cannot hold both slots.

1. **Reference shapes.** Each part of the stored Part Studio export is a solid keyed by its part
   name (`body.existing:true` must match exactly one; `object_not_found` / `selector_ambiguous`
   otherwise). For an assembly, every instance of the Assembly export under its transform.
2. **Sketches.** Geometry is built as given (lines, arcs, circles, rects, slots) on the plane
   frame of section 1, or, for a face support, on the FreeCAD face frame (`selectors.face_frame`:
   origin = the global origin projected onto the face plane, u = global +X projected onto the
   plane, or +Y when the normal is within 5 degrees of ±X, v = n × u). Constraints are **checked,
   not solved**: each one is evaluated on the given coordinates with a 1e-6 mm (1e-4 deg)
   tolerance; a violated one is `op_failed` `sketch_inconsistent` with the constraint path,
   because Onshape's solver would move the geometry away from what the card shows. DOF counting
   is not attempted (`dof: null`).
3. **Ops.** pad = prism (taper: draft angle on the side faces), fused into the body; pocket =
   prism cut (through all: to the body's bounding box plus 1 mm); hole = cylinder cut per position
   (+ counterbore cylinder), checked with the FreeCAD rules (`position_outside_face`,
   `hole_crosses_face_edge`, `position_in_face_opening`, `holes_overlap`); fillet/chamfer = OCC
   fillet/chamfer on the selected edges; insert = a copy of the body's solid at its Part Studio
   position; mate = the alignment of section 3.1.
4. **Selectors** use the FreeCAD resolution rules verbatim (section 3.4 of the FreeCAD plan), on
   the OCC faces and edges. The resolved geometry also yields the **anchor point** the compiler
   needs: an interior point of the face (or the midpoint of the edge) that lies on no other face
   or edge of the body.
5. **Metrics.** Bounding box, volume, per-body volume and box, interference = volume of the common
   of every pair of solids (bodies and reference parts, assembly instances), at most 20 pairs
   listed, `count` exact, with a 0.001 mm^3 floor so touching faces are not interference.

## 5. Compilation and execution (ADR-047.3–5)

`solus_api.connectors.onshape_design` compiles the validated plan and the local preview's anchor
points into an ordered list of **feature payloads** (`BTMFeature-134` / `BTMSketch-151`, the same
encoders as `onshape_sketch.py`, `onshape_cut.py` and `onshape_add_feature.py`).

- **Sketch planes.** A plane support compiles to the default plane, and a nonzero `offset_mm` to
  one `cPlane` OFFSET feature from it. A face support compiles the same way: the face's normal must
  be within 0.01 degrees of ±X, ±Y or ±Z (otherwise `invalid_plan` `unsupported_support` at
  `ops[i].support`), and the sketch goes on an OFFSET plane through the face, with the plan
  geometry transformed from the face frame (section 4.2) into that plane's frame. An extrude on a
  face whose normal opposes the default plane's normal is flipped. One construction plane is
  posted per distinct (plane, offset), shared by the sketches on it. Onshape's own face frame is
  never relied on.
- **Selector queries.** Each face/edge selector compiles to a `BTMIndividualQuery-138` with a
  `queryString` of the form
  `qContainsPoint(qOwnedByBody(<body query>, EntityType.FACE), vector(x, y, z) * millimeter)`
  using the anchor point (section 4.4), never an Onshape id from the model. `<body query>` is the
  existing part's id from the parts list, or `qCreatedBy(makeId("<feature id>"), EntityType.BODY)`
  for a body this plan created (feature ids come from each POST's response, so later payloads are
  completed just before they are posted). **Risk R1:** if a live Part Studio refuses a
  `queryString` query, the fallback is a `bodydetails` read after each geometry-creating feature
  and deterministic ids matched by the anchor point (one extra call per such feature); T9 decides.
- **Posting.** Payloads are posted in order to `/partstudios/d/{d}/w/{w}/e/{e}/features` (or the
  assembly's `/features` and `/instances`), each with `sourceMicroversion` = the previous response's
  microversion and `rejectMicroversionSkew: true`. A new body's part is renamed once after its first
  extrude (part metadata, 1 call).
- **Check.** After the last post: one `GET features` reads every posted feature's state; any
  `ERROR` state is a failure (`op_failed` `recompute_failed` with the op id the feature came from).
  One `GET parts` returns the new parts.
- **Rollback.** On any failure after the first post: `DELETE .../features/featureid/{id}` for every
  posted feature, newest first, then `op_failed` (`committed:false`). A failing delete stops the
  rollback and raises `rollback_incomplete` with the remaining feature ids.
- **Mates.** `insert` posts one instance. `mate` posts the moving instance's occurrence transform
  (the alignment the preview computed, re-derived from the posted instance's geometry), then the
  mate feature with two implicit mate connectors queried by anchor point.

## 6. Call accounting (ADR-047.9)

`calls = 1 (microversion) + construction planes + features + renames + 2 (feature states, parts)

- mate moves`.
The dry run states it; the real run admits it on the `CallMeter` before the first post
(`agent_write`), and returns `calls_used` (actual, including any rollback deletes). Rollback
  deletes are admitted without the degrade check, so a rollback is never refused halfway.
  A dry run costs exactly 1 call when the export is current.

## 7. Fingerprints

- **Microversion fingerprint**: the full SHA-256 (four 16-hex chunks) of
  `{"v":1,"d":<document>,"w":<workspace>,"e":<element>,"a":<assembly or null>,"m":<microversion>}`
  as canonical JSON. It is the stale guard (ADR-047.6) and the `document.fingerprint` on the card.
- **Plan fingerprint**: unchanged (FreeCAD section 9).

## 8. Error codes

The FreeCAD table (section 8) applies, plus:

| Code                  | Meaning                                                                   | `details`                                     |
| --------------------- | ------------------------------------------------------------------------- | --------------------------------------------- |
| `quota_insufficient`  | the meter cannot admit this build's calls; nothing written                | `{"needed": 13, "remaining": 4}`              |
| `export_unavailable`  | no STEP export of the element could be read or fetched; nothing previewed | `{"reason": "translation_failed"}`            |
| `rollback_incomplete` | a feature failed and not every posted feature could be deleted            | `{"op_id": …, "remaining": ["<feature id>"]}` |

New `invalid_plan` issue codes: `unsupported_op`, `unsupported_support`, `assembly_op_order`,
`cad_required`.
New `op_failed.reason` values: `sketch_inconsistent`, `feature_rejected` (Onshape refused a POST).
Onshape's own `quota_exhausted` / `quota_degraded` / `invalid_credentials` pass through as the
existing Onshape tool errors.

## 9. Gate wiring

`onshape.build_design` is a `ConfirmedOnshapeTool` (`requires_complete_preview`), listed in the
preview-binding set of `onshape_tools.py` and in the gate's dry-run set. The preview binding
remembers the canonical args and rows; execution refuses unless the re-run preview's rows match.
It never auto-runs in Build or Guide mode. `design.dry_run` stays the one reviewed direct-invoke
adapter (test_sol_runtime). Data-collection events: one per dry run and per build
(`design_dry_run`, `design_build` with op counts, call counts and outcome; no ids, names or
geometry).
