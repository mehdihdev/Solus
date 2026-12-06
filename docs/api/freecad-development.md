# FreeCAD live design — SOLUSDEV-331

Tool contract for the `freecad` MCP fork (`integrations/mcp/freecad/`) and the Solus
FreeCAD add-on it talks to. This extends the bridge/companion path (ADR-031) with the live
add-on of ADR-045 and the one-action design plan of ADR-046. It adds **no HTTP route** to
the cloud API: every tool is a bridge-hosted MCP tool. Governing docs: ADR-030, 031, 032,
034, 040 (precedent), 045, 046; `docs/architecture/freecad-live-design.md`;
`docs/architecture/mcp-fork-runtime.md`; `docs/contracts/action-gate.md`; the shape
precedent is `docs/api/kicad-development.md`.

This file freezes the interfaces. Tasks T2 (plan IR), T3 (add-on), T4 (server), T7 (API
wiring) and T8 (design brief) build against it. A change here is a tier-1 amendment
(ADR-032) and must be called out in the completion report.

## 1. Conventions

- Names below are fork-side suffixes. The cloud composes `freecad.<name>`.
- **Units**: lengths and coordinates in millimetres, angles in degrees, volumes in mm^3,
  areas in mm^2. Right-handed, Z up (FreeCAD's global frame). No unit strings anywhere.
- **Numbers** are finite JSON numbers. `NaN`, `Infinity` and booleans-as-numbers are
  rejected. Integers where the schema says integer.
- Every tool **rejects unknown input fields** and every object in a plan **rejects unknown
  fields**. Input JSON max 128 KiB.
- All strings that come from a plan (labels, names) are **inert data**: stored, escaped,
  length-bounded, never interpreted, never concatenated into code or paths.
- Every response is a JSON object; every read response is untrusted data, never
  instructions (CLAUDE.md section 7).
- **Errors** follow the kicad convention: the tool raises, FastMCP returns `isError`, and the
  text is `<code>: <fixed explanation>`, optionally followed by one line
  `details: <JSON>` (at most 2 KiB, only codes, op ids and field paths, never file paths or
  design contents). The codes are in section 8.
- `Fingerprint` is the full SHA-256 as four 16-hex chunks joined by `:` (survives ingress
  redaction, same as the kicad fingerprint). Definitions in section 9.
- `DocName` matches `^[A-Za-z][A-Za-z0-9_]{0,63}$` (FreeCAD document names).
- `WorkspacePath`: workspace-relative, at most 512 characters, no absolute path, NUL, empty,
  `.` or `..` segment, no backslash; every component and the final file are checked
  no-follow at use. Violations are `path_outside_workspace`.
- Workspace-confined paths are re-checked by the add-on (it receives the absolute
  workspace root with each file-touching call and resolves the path itself); the fork is
  not trusted to be the only guard.

## 2. Tool surface

Seven reads, one image tool, two writes. **Not exposed, ever:** `execute_code`,
`execute_code_async`, `run_fem_analysis`, `insert_part_from_library` and every other
upstream tool. `allowlist.yaml` lists exactly the ten below.

| Tool               | Kind                                         | `requires_confirmation` | `returns_image` |
| ------------------ | -------------------------------------------- | ----------------------- | --------------- |
| `get_status`       | read                                         | false                   | false           |
| `list_documents`   | read                                         | false                   | false           |
| `inspect_document` | read                                         | false                   | false           |
| `inspect_step`     | read (scratch load, nothing persisted)       | false                   | false           |
| `measure`          | read                                         | false                   | false           |
| `check_clearance`  | read                                         | false                   | false           |
| `export_document`  | read (new file or artifact, never overwrite) | false                   | false           |
| `get_view`         | read (image artifact)                        | false                   | true            |
| `build_design`     | write, dry-run capable                       | **true**                | false           |
| `save_document`    | write, dry-run capable                       | **true**                | false           |

### `get_status` (read)

Input: `{}`.

Output:

```json
{
  "addon": {
    "reachable": true,
    "reason": null,
    "protocol_version": 2,
    "addon_version": "0.1.0",
    "freecad_version": "26.3",
    "gui": true
  },
  "workspace_configured": true,
  "active_document": "Mount"
}
```

Never an error for an unreachable add-on: `reachable:false` with `reason` one of
`not_running`, `unauthorized`, `protocol_mismatch`, `timeout`, and no other field invented
(`protocol_version`, `addon_version`, `freecad_version`, `gui`, `active_document` are
`null`). This is the tool SOL calls first, and the one that tells it to offer add-on setup.

### `list_documents` (read)

Input: `{}`. Output:

```json
{
  "documents": [
    {
      "name": "Mount",
      "label": "Wrist camera mount",
      "file_path": "cad/mount.FCStd",
      "outside_workspace": false,
      "is_active": true,
      "object_count": 14,
      "modified": false,
      "fingerprint": "0123456789abcdef:0123456789abcdef:0123456789abcdef:0123456789abcdef"
    }
  ]
}
```

At most 32 documents (sorted by name). `file_path` is workspace-relative, or `null` when the
document was never saved or lives outside the workspace (`outside_workspace:true`). An absolute
or escaping `file_path` (one that resolves outside the workspace) is replaced by `null` with
`outside_workspace:true`; the absolute path is never returned.

### `inspect_document` (read)

Input: `{document:DocName, max_objects?:integer 1..500 (default 200)}`.

Output:

```json
{
  "document": "Mount",
  "fingerprint": "<Fingerprint>",
  "truncated": false,
  "objects": [
    {
      "name": "Pad",
      "label": "Pad",
      "type_id": "PartDesign::Pad",
      "visible": true,
      "placement": {
        "position_mm": [0, 0, 0],
        "axis": [0, 0, 1],
        "angle_deg": 0
      },
      "shape": {
        "bbox_mm": { "min": [0, 0, 0], "max": [40, 30, 5] },
        "volume_mm3": 5812.4,
        "area_mm2": 3120.7,
        "solid_count": 1,
        "face_count": 14,
        "edge_count": 36,
        "is_valid": true
      },
      "sketch": { "dof": 0, "geometry_count": 6, "constraint_count": 14 },
      "parent": "Body"
    }
  ]
}
```

`shape` and `sketch` are `null` where an object has none. `type_id`, `name` and `label` are
data; labels are truncated to 120 characters. Properties are not dumped (only the fields
above), so no unbounded content reaches the model.

### `inspect_step` (read)

Input: `{path:WorkspacePath ending .step or .stp (case-insensitive)}`. File max 50 MiB.
The add-on loads it into a hidden scratch document, reads it, closes the scratch document.
Nothing is added to any open document and nothing is written.

Output:

```json
{
  "path": "cad/so101/wrist.step",
  "bbox_mm": { "min": [0, 0, 0], "max": [30, 20, 12] },
  "volume_mm3": 4210.5,
  "area_mm2": 2890.1,
  "solid_count": 1,
  "face_count": 38,
  "planar_faces": [{ "normal": [0, 0, 1], "centroid_mm": [15, 10, 12], "area_mm2": 410.2 }],
  "cylindrical_faces": [
    {
      "axis_point_mm": [5, 5, 0],
      "axis": [0, 0, 1],
      "radius_mm": 1.6,
      "area_mm2": 40.3
    }
  ],
  "truncated": { "planar_faces": false, "cylindrical_faces": false },
  "features": {
    "holes": [
      {
        "center_mm": [5, 5, 6],
        "axis": [0, 0, 1],
        "diameter_mm": 3.2,
        "depth_mm": 12,
        "fits": "M3 clearance"
      }
    ],
    "hex_recesses": [
      {
        "center_mm": [5, 5, 1.65],
        "axis": [0, 0, 1],
        "across_flats_mm": 5.6,
        "depth_mm": 3.3,
        "fits": "M3 nut",
        "through_hole_diameter_mm": 3.2
      }
    ],
    "truncated": false
  }
}
```

Keys arrive in the order shown in prose here, not the example: the summary, then `features` and
`truncated`, then `cylindrical_faces` and `planar_faces` last, because SOL reads a tool result
through a size cap (16,000 characters for this tool, `bridge/allowlist.py`) and the recognised
features must survive it. Planar faces sorted by area descending, at most 100; cylindrical faces at most 50. These are
the geometry SOL needs to write face selectors (normal + near point) and hole positions
without ever being given an index.

`features` is recognised from the faces small enough to be a fastener feature (planar walls up
to 200 mm², bores up to 4 mm radius, at most 600 of each, not the capped lists above;
`features.truncated` is true when more were present), under the call's deadline, in the add-on's pure
`recognize.py` (SOLUSDEV-331 live finding: SOL could not find "the two M3 hex-nut recesses" on
the SO-101 wrist from raw faces). `holes`: concave cylinders 1-7 mm in diameter that wrap at
least 225 degrees (concave fillets wrap less), split faces merged; `center_mm` is mid-depth on the
axis; `fits` names the ISO 273 clearance size or is null. At most 40, sorted by diameter then
position. `hex_recesses`: three pairs of opposite inward-facing walls 60 degrees apart around one
axis, across-flats 3-9 mm; `fits` names the ISO 4032 nut a printed pocket (nominal to +0.8 mm)
takes, or null; `through_hole_diameter_mm` is a recognised hole on the same axis, or null. At
most 20. Both are geometry, never names from the file.

### `measure` (read)

Input: `{document:DocName, what:"bbox"|"volume"|"area"|"center_of_mass"|"distance", object:string(1..120), other?:string(1..120)}`.
`other` is required for, and only allowed with, `distance`. `object`/`other` are FreeCAD
object `Name`s as returned by `inspect_document`; they are looked up by exact name, never
evaluated.

Output: `{document, what, object, other?, value}` where `value` is
`{min:[x,y,z], max:[x,y,z], size:[x,y,z]}` for `bbox`; a number for `volume` (mm^3) and `area`
(mm^2); `[x,y,z]` for `center_of_mass`; and for `distance`
`{min_distance_mm:number, closest_points_mm:[[x,y,z],[x,y,z]]}` (0 when touching or
overlapping). A missing object is `object_not_found`; a non-solid for `volume` is
`not_a_solid`.

### `check_clearance` (read)

Input: `{document:DocName, objects:[string] (2..16, unique), min_clearance_mm?:number 0..100 (default 0)}`.

Output:

```json
{
  "document": "Mount",
  "pairs": [
    {
      "a": "Body",
      "b": "Camera",
      "min_distance_mm": 0.0,
      "interference_volume_mm3": 12.5,
      "closest_points_mm": [
        [1, 2, 3],
        [1, 2, 3]
      ],
      "status": "interfering"
    }
  ],
  "any_interference": true
}
```

All `n*(n-1)/2` pairs (at most 120). `status` is `clear` (distance > `min_clearance_mm`),
`below_min` (0 < distance <= `min_clearance_mm`), `touching` (distance 0, interference volume 0) or `interfering` (interference volume > 0). Computed from real shapes (common/distance);
a pair that cannot be computed is `op_failed` for the whole call, never reported `clear`.

### `export_document` (read)

Input: `{document:DocName, format:"fcstd"|"step"|"stl", path?:WorkspacePath}`.

- With `path`: writes a **new** file in the workspace. An existing file is refused
  (`file_exists`); nothing is ever overwritten. The extension must match `format`
  (`.FCStd`, `.step`/`.stp`, `.stl`).
- Without `path`: the file is written to the fork's private artifact directory and
  published as the call's artifact, the same way the kicad fork publishes PDFs
  (`publish_artifact`; the companion uploads it). This is how the FCStd connector
  (`freecad.export_document` acquirer) obtains a document. `fcstd` is written with
  `saveCopy`, so the open document's own file path, modified flag and fingerprint do not change.
- Size cap 64 MiB.

Output: `{document, format, path:WorkspacePath|null, artifact:{filename,size_bytes}|null, size_bytes, sha256:Fingerprint}`
(exactly one of `path`, `artifact` is non-null).

### `get_view` (read, image)

Input: `{document:DocName, view?:"isometric"|"front"|"back"|"left"|"right"|"top"|"bottom" (default "isometric"), width_px?:integer 256..1600 (default 1024), height_px?:integer 256..1600 (default 768), highlight?:[string] (at most 16 object names)}`.

Needs a FreeCAD GUI (offscreen render of the 3D view, fit to the visible objects, then
restoring the user's camera). The PNG is at most 2 MiB and is published as the artifact.
`returns_image:true`: the cloud never offers the tool to the model for direct image content;
it reads the uploaded artifact (the kicad PDF precedent).

Output: `{document, view, width_px, height_px, artifact:{filename,size_bytes}}`. Headless
FreeCAD: `addon_unavailable` with detail `gui_required`.

### `build_design` (write, dry-run capable, confirmation required)

Input:

```json
{
  "plan": { "...DesignPlan, section 3..." },
  "expected_fingerprint": "<Fingerprint>",
  "expected_absent": true,
  "dry_run": false
}
```

Exactly one of `expected_fingerprint` (the target document exists) or `expected_absent:true`
(it does not; the build creates it). `dry_run` default false.

`build_design` requires a configured workspace: with none linked, every call (dry-run or not)
is refused with `path_outside_workspace`.

The whole plan is the one action (ADR-046.1). A change to the plan is a new call and a new
card (ADR-046.4). It never auto-runs in any mode.

**Dry run** (the card preview, ADR-046.2): validates the plan (section 3), then builds it in a
hidden scratch document (for an existing target, a scratch copy of its saved-state-equivalent
content), reads the result and deletes the scratch document. It never modifies, saves or
dirties the target document (its fingerprint is unchanged after). Output:

```json
{
  "dry_run": true,
  "plan_fingerprint": "<Fingerprint>",
  "document": {
    "name": "Mount",
    "exists": true,
    "fingerprint": "<Fingerprint>|null"
  },
  "rows": [{ "n": 1, "kind": "document", "text": "Edit document Mount" }],
  "preview": [{ "label": "Document", "before": null, "after": "Edit document Mount" }],
  "metrics": {
    "bbox_mm": { "min": [0, 0, 0], "max": [40, 30, 5], "size": [40, 30, 5] },
    "volume_mm3": 5812.4,
    "bodies": [
      {
        "id": "mount",
        "name": "Body",
        "volume_mm3": 5812.4,
        "bbox_mm": { "min": [0, 0, 0], "max": [40, 30, 5] }
      }
    ],
    "sketches": [{ "id": "base_sketch", "dof": 0, "fully_constrained": true }],
    "interference": { "count": 0, "pairs": [] }
  },
  "warnings": []
}
```

`preview` is the same rows in the bridge's complete-preview contract, `{label, before, after}`
(the shape the KiCad and machine forks use; the API's approval gate reads only it): `label` is
`Document`, `Step <k>` (a wrapped op line is `Step <k> (cont.)`), `Save`, `Check` (result rows) or
`Warning`; `before` is null; `after` is the row text. SOLUSDEV-331 live finding: without it every
successful dry run was refused as an incomplete preview.

`rows` are the preview rows of section 6 (plan rows plus result rows, at most 40 in total).
`interference.pairs` are `{a,b,volume_mm3}` between solids in the resulting document
(including solids that were already there), at most 20 listed, `count` exact. `warnings` are
fixed-vocabulary strings (`sketch_underconstrained:<id>`, `interference_present`,
`overwrites_existing_file`). A failed trial build is an error (`op_failed` or
`invalid_plan`), never a "preview with failures".

**Real run:** re-validates, takes the document fingerprint and compares it with
`expected_fingerprint` (mismatch: `stale_plan`, nothing written; `expected_absent:true` while
the document exists is also `stale_plan`), then executes the ops in **one FreeCAD
transaction** on the GUI thread. Each op recomputes and checks `isValid`. Any failure aborts the
whole transaction (the document is exactly as before; for a new document it is closed and not
created) and raises `op_failed` with the failing op. Success is one undo step in FreeCAD.
Output:

```json
{
  "dry_run": false,
  "plan_fingerprint": "<Fingerprint>",
  "document": {"name": "Mount", "fingerprint_before": "<Fingerprint>|null", "fingerprint_after": "<Fingerprint>"},
  "built_ops": [{"id": "mount", "op": "body", "status": "ok"}],
  "metrics": {"...same shape as the dry run..."},
  "saved": {"path": "cad/mount.FCStd", "size_bytes": 20481}
}
```

`saved` is `null` unless the plan ends with a `save` op. The save runs after the transaction
commits; a save failure leaves the (committed, undoable) build in the open document and
raises `op_failed` with `op:"save"`, `committed:true` in the details.

### `save_document` (write, dry-run capable, confirmation required)

Input: `{document:DocName, expected_fingerprint:Fingerprint, path?:WorkspacePath ending .FCStd, overwrite?:boolean (default false), dry_run?:boolean}`.

`path` omitted means save in place: the document must already have a workspace file. With
`path` (Save As): the file must not exist unless `overwrite:true`.

Dry run output: `{dry_run:true, document, path, exists:boolean, would_overwrite:boolean, rows:[...]}`
(preview rows, section 6). Real run output: `{dry_run:false, document, path, size_bytes, sha256:Fingerprint, fingerprint:Fingerprint}`.
`stale_plan` when the fingerprint no longer matches; `file_exists` for an existing path without
`overwrite`.

## 3. DesignPlan

The plan format is the `solus_contracts.design` contract (ADR-047.7, promoted from the fork as
ADR-046.5 foresaw): `packages/contracts/python/solus_contracts/design/` (stdlib only, so the same
validator runs in the API, the fork and inside FreeCAD's bundled Python), schema `plan_schema.json`
beside it. The fork's launcher puts the contracts on its import path; the add-on build copies them
into the add-on's `ops/`. The assembly ops `insert` and `mate` (ADR-047.8,
`docs/api/onshape-design.md` section 3.1) are part of the contract but **unsupported in FreeCAD**:
a plan containing one is `invalid_plan` `unsupported_op` at `ops[i].op`, refused by the fork and
again by the add-on before anything runs.

```json
{
  "schema_version": 1,
  "title": "Wrist camera mount",
  "document": "WristMount",
  "ops": [{ "id": "mount", "op": "body", "name": "Mount" }]
}
```

| Field            | Type        | Rule                                                   |
| ---------------- | ----------- | ------------------------------------------------------ |
| `schema_version` | integer     | must be `1`                                            |
| `title`          | string      | 1..120 characters, display only                        |
| `document`       | DocName     | the target document (existing, or created when absent) |
| `ops`            | array of Op | 1..60 ops, executed in order                           |

### 3.1 Common op fields

| Field   | Type   | Rule                                                                                                            |
| ------- | ------ | --------------------------------------------------------------------------------------------------------------- |
| `id`    | string | required, `^[a-z][a-z0-9_]{0,31}$`, unique in the plan                                                          |
| `op`    | string | required, one of `body`, `import_step`, `sketch`, `pad`, `pocket`, `hole`, `fillet`, `chamfer`, `place`, `save` |
| `label` | string | optional, 1..120 characters, display only (truncated to 60 in rows)                                             |

### 3.2 Bounds

| Kind       | Range            | Fields                                                                                                                                                         |
| ---------- | ---------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| dimension  | 0.01 .. 2000 mm  | `length_mm`, `depth_mm`, `diameter_mm`, `radius_mm`, `size_mm`, `width`, `height`, `length` (slot), geometry radii                                             |
| coordinate | -2000 .. 2000 mm | every point component, `offset_mm`, `shift_mm`, `near`, `distance_x/y` value                                                                                   |
| angle      | per field        | `rotation_deg` -360..360; `taper_deg` -45..45; arc `start_deg`/`end_deg` -360..360; slot `angle_deg` -360..360; constraint `angle` value 0..360 exclusive of 0 |
| counts     | fixed            | at most 60 ops; at most 64 geometry items and 128 constraints per sketch; at most 32 hole positions; at most 16 edge selectors                                 |
| text       | fixed            | `label`/`title` 120, names 64, paths 512                                                                                                                       |
| plan size  | fixed            | canonical JSON at most 128 KiB                                                                                                                                 |

A value outside its range, non-finite, or of the wrong type is `invalid_plan`. Bounds are
checked by the validator in the fork **and** again by the add-on.

### 3.3 References

Every reference names an **earlier** op id, so a plan is acyclic by construction and a
dangling or forward reference is `invalid_plan` (`dangling_reference`, `forward_reference`).
The reference must have the right kind:

- `body`: a body-defining op (`body` or `import_step`).
- `sketch`: a `sketch` op; its `body` is the pad/pocket's body.
- selector `of`: an earlier solid-producing op (`body`, `import_step`, `pad`, `pocket`,
  `hole`, `fillet`, `chamfer`, `place`). It selects geometry on that op's resulting solid.
  When omitted it means the tip of the op's own `body` at the moment the op runs.
- a `save` op is last and at most one; an op after it is `invalid_plan`.

### 3.4 Selectors (geometry, never indices)

Faces and edges are resolved from geometry (ADR-045.5). A plan never carries a face or edge
index, name or `Face3` string; an unknown field is rejected.

`FaceSelector`:

```json
{ "normal": [0, 0, 1], "near": [10, 5, 5], "of": "pad_base" }
```

`normal` is a nonzero finite vector (length at least 1e-6; direction is what counts), `near` a
coordinate point, `of` optional (3.3). Resolution: among the **planar** faces of the
referenced solid, keep those whose outward normal is within 5 degrees of `normal`; choose the
one nearest to `near` (distance from the point to the face); the nearest must be within
1.0 mm of the point (`no_match` otherwise); two candidates within 0.01 mm of each other are
`ambiguous`. A failure is `op_failed` with detail `selector_no_match` or `selector_ambiguous`.

`EdgeSelector`:

```json
{
  "near": [20, 15, 5],
  "direction": [1, 0, 0],
  "within_mm": 1.0,
  "of": "pad_base"
}
```

`near` a coordinate point, `direction` optional nonzero vector, `within_mm` optional
0.01..50 (default 1.0), `of` optional. Resolution: keep edges whose minimum distance to `near`
is at most `within_mm` and, if `direction` is given, whose tangent at the nearest point is
within 5 degrees of parallel (sign ignored). Exactly one must remain (`selector_no_match`
or `selector_ambiguous`). Two selectors resolving to the same edge collapse to one.

### 3.5 Ops

#### `body`

| Field      | Type    | Rule                                                                                                                        |
| ---------- | ------- | --------------------------------------------------------------------------------------------------------------------------- |
| `name`     | string  | 1..64, the PartDesign Body label                                                                                            |
| `existing` | boolean | default false; true adopts the existing Body object named `name` (must exist, else `object_not_found`) and keeps editing it |

Defines a body id used by later ops.

#### `import_step`

| Field  | Type          | Rule                                 |
| ------ | ------------- | ------------------------------------ |
| `path` | WorkspacePath | `.step` or `.stp`, file max 50 MiB   |
| `name` | string        | 1..64, the label of the Body created |

Imports the file into a new Body as its base feature (so later pockets, holes, fillets and
sketches apply to it). Defines a body id. Refused with `path_outside_workspace`,
`file_not_found` (workspace file missing) or `op_failed` `step_import_failed`.

#### `sketch`

| Field                       | Type                | Rule                                                                                           |
| --------------------------- | ------------------- | ---------------------------------------------------------------------------------------------- | ---- | --------------------------------------------------------------------------------------------- |
| `body`                      | id                  | a body-defining op                                                                             |
| `support`                   | Support             | exactly one of `{"plane":"XY"                                                                  | "XZ" | "YZ","offset_mm":number}`(offset default 0, along the plane normal) or`{"face":FaceSelector}` |
| `geometry`                  | array of Geometry   | 1..64                                                                                          |
| `constraints`               | array of Constraint | 0..128 (default empty)                                                                         |
| `require_fully_constrained` | boolean             | default false; true makes a sketch with remaining DOF an `op_failed` `sketch_underconstrained` |

Sketch frame, local `(u, v)` to global: plane `XY`: `(x, y)`, normal +Z; `XZ`: `(x, z)`,
normal -Y; `YZ`: `(y, z)`, normal +X (FreeCAD's convention). For a face support: origin is the
projection of the global origin onto the face plane, `u` is the unit projection of global +X
onto the plane (global +Y when the normal is within 5 degrees of +/-X), `v = n x u`, with `n`
the face's outward normal. Sketch coordinates are in mm in that frame.

Placement: a sketch on a face, or on a plane of a body that has been moved by `place`, is
attached with a `Deactivated` map mode and an explicit placement computed from the frame above,
so it does not follow later topological changes of the supporting face (no topological-naming
dependence). A sketch on an unmoved origin plane uses the plane attachment.

Geometry items (all coordinates `[u, v]` in the sketch frame, each component -2000..2000;
every item has a sketch-local `id` `^[a-z][a-z0-9_]{0,15}$`, unique in the sketch, required
only if a constraint refers to it, otherwise an id is assigned `g1`, `g2`, ... in order):

| `type`   | Fields                                               | Notes                                                                                                                                                        |
| -------- | ---------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `line`   | `start`, `end`                                       | length at least 0.01                                                                                                                                         |
| `arc`    | `center`, `radius`, `start_deg`, `end_deg`           | counter-clockwise from `start_deg` to `end_deg`; the sweep is `(end_deg - start_deg) mod 360` and must not be 0 (use a `circle` for a full turn)             |
| `circle` | `center`, `radius`                                   |                                                                                                                                                              |
| `rect`   | `origin`, `width`, `height`                          | axis-aligned in the sketch frame, `origin` is the lower-left corner; expands to 4 lines with coincident, horizontal and vertical constraints already applied |
| `slot`   | `center`, `length`, `width`, `angle_deg` (default 0) | `length` is the overall length including both round ends and must exceed `width`                                                                             |

Constraint: `{"kind":K, "refs":[Ref,...], "value":number}` (`value` present exactly for the
dimensional kinds). A `Ref` is a geometry id (`"g1"`) or a part of it (`"g1.start"`). Parts:
`line`: `start`, `end`; `arc`: `start`, `end`, `center`; `circle`: `center`; `rect`: corners
`bl`, `br`, `tr`, `tl` and edges `bottom`, `right`, `top`, `left`; `slot`: `start`, `end`
(the two cap centres), `center`.

| `kind`                      | `refs`                                                         | `value`              |
| --------------------------- | -------------------------------------------------------------- | -------------------- |
| `coincident`                | 2 points                                                       | none                 |
| `horizontal`, `vertical`    | 1 line or rect edge, or 2 points                               | none                 |
| `parallel`, `perpendicular` | 2 lines or rect edges                                          | none                 |
| `equal`                     | 2 geometries of the same kind (line/line, arc or circle pairs) | none                 |
| `tangent`                   | 2 of line, arc, circle                                         | none                 |
| `fix`                       | 1 point or geometry                                            | none                 |
| `radius`, `diameter`        | 1 arc or circle                                                | dimension            |
| `length`                    | 1 line or rect edge                                            | dimension            |
| `distance_x`, `distance_y`  | 2 points (value is refs[1] minus refs[0] on that axis)         | coordinate           |
| `angle`                     | 2 lines or rect edges                                          | degrees, 0 < v < 360 |

A ref to a missing geometry, a part the type lacks, or the wrong arity or type is
`invalid_plan`.

#### `pad`

| Field       | Type   | Rule                                                                                 |
| ----------- | ------ | ------------------------------------------------------------------------------------ |
| `sketch`    | id     | a `sketch` op                                                                        |
| `length_mm` | number | dimension                                                                            |
| `direction` | enum   | `normal` (default, along the sketch normal), `reversed`, `symmetric` (half each way) |
| `taper_deg` | number | -45..45, default 0                                                                   |

#### `pocket`

| Field         | Type    | Rule                                                                         |
| ------------- | ------- | ---------------------------------------------------------------------------- |
| `sketch`      | id      | a `sketch` op                                                                |
| `depth_mm`    | number  | dimension; exactly one of `depth_mm` and `through_all`                       |
| `through_all` | boolean | `true`; `false` counts as absent                                             |
| `direction`   | enum    | `into` (default, opposite the sketch normal, into the material), `symmetric` |

#### `hole`

| Field         | Type               | Rule                                                                                                                             |
| ------------- | ------------------ | -------------------------------------------------------------------------------------------------------------------------------- |
| `body`        | id                 | a body-defining op                                                                                                               |
| `face`        | FaceSelector       | the face to drill from; the hole axis is the negative outward normal                                                             |
| `positions`   | array of `[x,y,z]` | 1..32 coordinate points, projected onto the face plane; positions closer together than the widest cut are refused as `invalid_plan` `holes_overlap`; each hole's centre and rim (24 points sampled around the counterbore's rim when larger) must lie on the face: else `op_failed` `position_outside_face` (centre off the face), `hole_crosses_face_edge` (centre on it, rim over its edge) or `position_in_face_opening` (centre or rim in an opening such as an existing hole); `details.position` is the failing index |
| `diameter_mm` | number             | dimension                                                                                                                        |
| `depth_mm`    | number             | dimension; exactly one of `depth_mm` and `through_all`                                                                           |
| `through_all` | boolean            | `true`; `false` counts as absent                                                                                                 |
| `counterbore` | object, optional   | `{"diameter_mm":number,"depth_mm":number}`; diameter greater than `diameter_mm`; depth less than the hole depth when blind       |

Implementation: a hole is built as a pocketed circle per position (plus a second, shallower
and wider pocketed circle for the counterbore), not as `PartDesign::Hole`. The plan IR, the
card row and the fingerprint are unaffected.

#### `fillet` and `chamfer`

| Field                  | Type                  | Rule                                                                                          |
| ---------------------- | --------------------- | --------------------------------------------------------------------------------------------- |
| `body`                 | id                    | a body-defining op                                                                            |
| `edges`                | array of EdgeSelector | 1..16                                                                                         |
| `radius_mm` (`fillet`) | number                | dimension; must be less than the smallest adjacent face dimension or the op fails `op_failed` |
| `size_mm` (`chamfer`)  | number                | dimension                                                                                     |

#### `place`

Moves a whole body by aligning one of its faces to a target, then offsetting.

| Field          | Type         | Rule                                                                                                                             |
| -------------- | ------------ | -------------------------------------------------------------------------------------------------------------------------------- | ---- | ------------------------- |
| `body`         | id           | the body to move                                                                                                                 |
| `face`         | FaceSelector | a face of the moving body (`of` defaults to its tip)                                                                             |
| `target`       | object       | exactly one of `{"face":FaceSelector}` (`of` required, naming another body-defining op or one of its features) or `{"plane":"XY" | "XZ" | "YZ","offset_mm":number}` |
| `offset_mm`    | number       | coordinate, default 0; gap along the target normal (positive separates the faces)                                                |
| `shift_mm`     | `[x,y,z]`    | coordinate, default `[0,0,0]`; global translation applied last                                                                   |
| `rotation_deg` | number       | -360..360, default 0; rotation about the target normal through the target point                                                  |

Order of application: rotate the body so its face's outward normal is anti-parallel to the
target normal (the faces meet); translate so the face's selector point lands on the target's
selector point (the plane's origin offset for a plane target); rotate by `rotation_deg`
about the target normal through that point; translate by `offset_mm` along the target
normal; translate by `shift_mm`. The body's placement is set (non-parametric).

#### `save`

| Field  | Type          | Rule                                                                                                                                                                                                                                                           |
| ------ | ------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `path` | WorkspacePath | optional, ends `.FCStd`; omitted means save in place (the document must have a workspace file, else `invalid_plan` `save_needs_path`); an existing different file is `op_failed` `file_exists` (a plan never overwrites; use `save_document` with `overwrite`) |

Must be the last op, at most one.

## 4. Add-on RPC

The add-on (`solus/addon/SolusFreeCAD/`, ADR-045) is the only process that runs FreeCAD
code. It registers a fixed method set and nothing else: no `execute_code`, no macros, no
generic attribute access, no calls into other add-ons.

- **Transport:** XML-RPC over HTTP POST to `http://127.0.0.1:<port>/RPC2`, loopback only (it
  binds `127.0.0.1`, never `0.0.0.0`). Default port 9886; the add-on tries 9886..9895 and
  records the one it bound in `~/.solus/freecad/rpc-port`.
- **Auth (protocol 2, mutual; the token never crosses the socket):** the token is a per-install
  random value (at least 32 bytes, base64url) in `~/.solus/freecad/rpc-token`, mode 0600, written
  by the companion's add-on install and read by the add-on through one `O_NOFOLLOW` descriptor.
  The fork receives it as the environment value `SOLUS_FREECAD_RPC_TOKEN` and the port as
  `SOLUS_FREECAD_RPC_PORT`, delivered by the companion (never by the cloud, never in model
  context). Every call is two requests (`solus/ops/rpc_auth.py`, shared by both sides; HMAC-SHA256
  over a domain tag, a role, the port and the parts below):
  1. `POST /RPC2/challenge` with `X-Solus-Client-Nonce` (32 hex). The add-on answers 200 with a
     one-time `X-Solus-Server-Nonce` and `X-Solus-Proof` = MAC("proof", its bound port, client
     nonce, server nonce). The fork checks the proof against the port it dialled before sending
     anything else: a listener without the token (another user squatting the port) cannot prove,
     and one relaying to the real add-on on another port proves the wrong port. Either is
     `addon_unavailable` `unauthorized`, and the listener never sees a request body.
  2. `POST /RPC2` with `X-Solus-Server-Nonce` and `X-Solus-Request-Mac` = MAC("request", port,
     nonce, SHA-256 of the body). The nonce is spent before the body is read (unknown, reused or
     older than 30 s: HTTP 401 with no detail; at most 64 outstanding, oldest dropped); a wrong
     MAC is 401 and never reaches a method. The reply carries `X-Solus-Reply-Mac` = MAC("reply",
     port, nonce, SHA-256 of the reply body); the fork discards an unsigned or mis-signed reply
     as `unauthorized`.
  The fork proves the listener on every call, so an add-on restart that lets another process
  take the port is caught on the next call. Phase 4 security finding H-1 (SOLUSDEV-331).
- **Web-page guards** (same as upstream's, re-implemented): requests with an `Origin` header
  are 403; `Content-Type` must be `text/xml`; `Host` must be a loopback name.
- **Payload:** every method takes exactly one string parameter (a JSON object as text, at most
  256 KiB) and returns one string (JSON text). The JSON envelope is
  `{"ok":true,"result":{...}}` or `{"ok":false,"error":{"code":"...","message":"...","details":{...}}}`.
  Plain strings avoid XML-RPC's 32-bit integer and `None` limits.
- **Execution:** each method runs on FreeCAD's GUI thread (queued, one at a time) with
  deadlines: reads 15 s, `solus.inspect_step` and `solus.export_document` 60 s,
  `solus.get_view` 30 s, `solus.build` 120 s. The fork's client deadline for each method is
  that figure plus 5 s of slack, so the add-on's own deadline answers first. A deadline is
  `op_failed` with one of two reasons: `rpc_timeout` (the call was still queued and has been
  cancelled; nothing ran, `committed:false`) or `rpc_timeout_outcome_unknown` (the call was
  already running on the GUI thread and outlived the wait; the outcome is unknown, the details
  carry no `committed` field, and the caller must re-read the document before acting again). A
  build that times out while running is aborted (the transaction is rolled back where the
  running call allows it).
- **Size caps:** a request is at most 256 KiB. The fork's client refuses a response larger than
  4 MiB (a screenshot or export manifest is far below that), failing as `addon_unavailable`
  `protocol_mismatch` without parsing it.
- **Re-validation:** the add-on re-validates every plan and path with the same
  `solus.ops.validate` the fork used; it never trusts the caller to have validated.

| Method                   | Request (JSON)                                                           | `result`                                                                                                                                               |
| ------------------------ | ------------------------------------------------------------------------ | ------------------------------------------------------------------------------------------------------------------------------------------------------ | -------------------------------------------- |
| `solus.hello`            | `{}`                                                                     | `{protocol_version:2, addon_version, freecad_version, gui:boolean, instance_id, methods:[string]}`                                                     |
| `solus.status`           | `{}`                                                                     | `{active_document:string                                                                                                                               | null, document_count:integer, busy:boolean}` |
| `solus.list_documents`   | `{workspace:string}`                                                     | as `list_documents`                                                                                                                                    |
| `solus.fingerprint`      | `{document:DocName}`                                                     | `{document, fingerprint:Fingerprint}` (or `document_not_found`)                                                                                        |
| `solus.inspect_document` | `{document, max_objects}`                                                | as `inspect_document`                                                                                                                                  |
| `solus.inspect_step`     | `{workspace, path}`                                                      | as `inspect_step`                                                                                                                                      |
| `solus.measure`          | `{document, what, object, other?}`                                       | as `measure`                                                                                                                                           |
| `solus.check_clearance`  | `{document, objects, min_clearance_mm}`                                  | as `check_clearance`                                                                                                                                   |
| `solus.export_document`  | `{workspace, document, format, path?, artifact_dir?}`                    | as `export_document`, the artifact written to `artifact_dir`, which must be exactly `<workspace>/solus-artifacts` (created by the fork; an existing, non-symlink directory) |
| `solus.get_view`         | `{document, view, width_px, height_px, highlight}`                       | `{width_px, height_px, png_base64}` (decoded at most 2 MiB)                                                                                            |
| `solus.build`            | `{workspace, plan, expected_fingerprint?, expected_absent?, dry_run}`    | as `build_design` output                                                                                                                               |
| `solus.save_document`    | `{workspace, document, expected_fingerprint, path?, overwrite, dry_run}` | as `save_document` output                                                                                                                              |

`workspace` is the absolute workspace root (the add-on re-confines paths against it). It must be one of the roots the companion registered in `~/.solus/freecad/workspaces.json` (mode 0600, `{"roots":[...]}`, real paths, newest 32 kept) when it handed the fork the token for that workspace; any other root, and any call when the registry is missing, loose, linked or malformed, is `path_outside_workspace` before the method runs. Uninstall removes the registry. Phase 4 security finding M-2. An
unknown method is the XML-RPC fault `-32601` (the fork maps it to `addon_unavailable`,
`protocol_mismatch`). `protocol_version` is bumped on any incompatible change here; the fork
refuses a mismatched add-on.

## 5. Dry run isolation

`solus.build` with `dry_run:true` and every preview computation must leave the user's
session untouched: no new visible document, no dirty flag on the target, no change to the
undo stack, no change to the document fingerprint, no files written. The add-on builds in a
hidden scratch document it creates and always closes (in a `finally`), and reports
`fingerprint` of the target before and after in tests.

## 6. Preview rows

Rows are what the approval card shows: at most **40**, each `{n:integer from 1, kind, text}`
with `kind` one of `document`, `op`, `result`, `save`, `warning`. `text` is a single line
(control characters stripped), at most 160 characters; any plan label is truncated to 60
characters with an ellipsis, and appears as inert text inside quotes. `rows.py` renders the
plan part from the plan alone (no FreeCAD needed); the add-on appends the result rows.

The fork renders the result and warning rows itself, from the add-on's numeric metrics
(bounding box, volume, interference counts) and a fixed vocabulary of warning codes. Free text
from the add-on (messages, FreeCAD error strings, object labels) never reaches the card.

Budget: at most 34 plan rows plus 6 result/warning rows. If the plan cannot be rendered in
34 rows even after merging, validation fails with `invalid_plan` `preview_too_large` (never a
silent truncation: if the human cannot review all of it, it does not run).

Merging rule: a `sketch` immediately followed by the `pad` or `pocket` that consumes it is
one row. Every other op is one row.

Long rows wrap onto continuation rows (same `kind`, two-space indent, no more than 160
characters each); nothing is cut. A sketch row lists every geometry item and every dimensional
constraint and counts the geometric ones. An explicit JSON `null` for an optional plan field
counts as absent (the round-trip form of `to_dict()`).

Templates (numbers printed with up to 3 significant decimals, trailing zeros removed, as
`40`, `2.5`, `0.125`):

| Row                       | Text                                                                                                                                                                                                                      |
| ------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| document (new / existing) | `New document WristMount` / `Edit document WristMount`                                                                                                                                                                    |
| `body`                    | `Body "Mount"` / `Continue body "Mount"`                                                                                                                                                                                  |
| `import_step`             | `Import cad/so101/wrist.step as body "Wrist"`                                                                                                                                                                             |
| sketch + pad              | `Sketch on XY plane (rectangle 40 x 30 mm at (0, 0), circle diameter 6 mm at (10, 15)) then pad 5 mm`                                                                                                                     |
| sketch + pocket           | `Sketch on face (normal 0 0 1 near 10 5 5) (slot 20 x 5 mm at (10, 5)) then pocket through all`                                                                                                                           |
| lone sketch               | `Sketch on XZ plane offset 2 mm (arc radius 8 mm center (0, 0) from 0 to 90 deg, line (0, 0) to (12, 0))`                                                                                                                 |
| `hole`                    | `Hole diameter 3.2 mm depth 8 mm at 2 positions on face (normal 0 0 1 near 10 5 5), counterbore diameter 6 mm depth 2 mm` (`through all` replaces `depth 8 mm`)                                                           |
| `fillet` / `chamfer`      | `Fillet radius 2 mm on 4 edges` / `Chamfer 1 mm on 2 edges`                                                                                                                                                               |
| `place`                   | `Place body "Mount" face (normal 0 0 -1 near 0 0 0) onto XY plane at 3 mm, offset 1 mm, shift (1, 2, 3), rotate 90 deg` (each clause only when nonzero; a face target reads `onto face (normal ... near ...) of <op id>`) |
| `save`                    | `Save to cad/mount.FCStd` / `Save in place`                                                                                                                                                                               |

Result rows (added at preview, `kind: result`): `Bounding box 40 x 30 x 5 mm`,
`Volume 5812.4 mm^3`, `Interference: none` or `Interference: 1 pair (Body / Camera, 12.5 mm^3)`,
`Sketch base_sketch: fully constrained` or `... 2 degrees of freedom left`. A `warning` row is
added for overwrites and interference. `save_document` rows: `Save document Mount to
cad/mount.FCStd (new file)`, `... (overwrites an existing file)`, `... (in place)`.

## 7. Limits (summary)

Plan: 60 ops, 128 KiB. Sketch: 64 geometry, 128 constraints. Hole: 32 positions. Selectors:
16 edges per fillet or chamfer. Rows: 40. STEP: 50 MiB. Export: 64 MiB. PNG: 2 MiB. Objects
listed: 500. Documents listed: 32. Clearance objects: 16. RPC request: 256 KiB. RPC response (client cap): 4 MiB. All limits are
named constants in `solus/ops/models.py` (and server-side equivalents), never magic numbers.

## 8. Error codes

Raised as `<code>: <fixed explanation>` (section 1). The first five are the stable core.

| Code                     | Meaning                                                                            | `details`                                                                            |
| ------------------------ | ---------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------ |
| `invalid_plan`           | the plan or arguments fail validation; nothing ran                                 | `{"issues":[{"path":"ops[3].length_mm","code":"out_of_range"}]}` (at most 20 issues) |
| `op_failed`              | an op failed while building; the whole transaction was aborted                     | `{"op_id":"pad_base","op":"pad","reason":"recompute_failed","committed":false}`      |
| `stale_plan`             | the document changed since the preview (fingerprint mismatch); nothing was written | `{}`                                                                                 |
| `addon_unavailable`      | the add-on is not running, unauthorised, mismatched or cannot do this headless     | `{"reason": …}`, one of `not_running`, `unauthorized`, `protocol_mismatch`, `timeout`, `gui_required` |
| `path_outside_workspace` | a path is outside the linked workspace, absolute, traversing or a symlink          | `{}`                                                                                 |
| `document_not_found`     | no open document by that name                                                      | `{}`                                                                                 |
| `object_not_found`       | no object by that exact name in the document                                       | `{}`                                                                                 |
| `file_not_found`         | a workspace file (STEP) does not exist                                             | `{}`                                                                                 |
| `file_exists`            | a new-file write would overwrite                                                   | `{}`                                                                                 |
| `not_a_solid`            | the object has no solid shape for this measurement                                 | `{}`                                                                                 |

`op_failed.reason` values: `recompute_failed`, `invalid_shape`, `selector_no_match`,
`selector_ambiguous`, `position_outside_face`, `hole_crosses_face_edge`, `position_in_face_opening`, `sketch_underconstrained`, `solver_failed`,
`step_import_failed`, `object_not_found`, `file_exists`, `rpc_timeout`,
`rpc_timeout_outcome_unknown`, `save_failed`. `details.committed` is optional: present
(`true`/`false`) when the add-on knows whether the document was changed, absent for
`rpc_timeout_outcome_unknown`.
`invalid_plan` issue codes include `unknown_field`, `missing_field`, `wrong_type`,
`out_of_range`, `not_finite`, `too_many_ops`, `duplicate_id`, `dangling_reference`,
`forward_reference`, `wrong_reference_kind`, `bad_constraint`, `preview_too_large`,
`save_not_last`, `save_needs_path`, `bad_path`, `string_too_long`, `bad_value`, `bad_text`,
`bad_geometry`, `conflicting_fields`, `too_many_items`, `plan_too_large`, `unknown_op`,
`holes_overlap`, `unsupported_op`, `assembly_op_order`.

Fixed explanations only: no paths, design contents or ingested text are ever embedded in an
error message.

## 9. Fingerprints

### Document fingerprint

The fingerprint of an open document is the SHA-256 of the canonical JSON of its **state
description**:

```json
{
  "v": 1,
  "name": "Mount",
  "objects": [
    {
      "name": "Pad",
      "type_id": "PartDesign::Pad",
      "label": "Pad",
      "placement": [0, 0, 0, 0, 0, 0, 1],
      "shape": {
        "volume_mm3": 5812.4,
        "bbox_mm": [0, 0, 0, 40, 30, 5],
        "faces": 14,
        "edges": 36
      }
    }
  ]
}
```

- `objects` sorted by `name`; `placement` is `[x, y, z, qx, qy, qz, qw]`; `shape` is `null`
  for objects without a shape. Floats rounded to 4 decimals for placement and 3 for volume and
  bounding box, `-0.0` normalised to `0.0`.
- **Excluded** (so viewing, selecting, saving and exporting never go stale): visibility,
  camera, selection, view providers, file path, the modified flag, timestamps, undo state.
- Canonical JSON: `json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False)`
  as UTF-8; digest rendered as four 16-hex chunks joined by `:`.
- `solus/ops/fingerprint.py` implements the digest of a state description (pure, testable
  without FreeCAD). The add-on builds the state description from the real document.

### Plan fingerprint

The same digest over the plan's normalised form (`DesignPlan.to_dict()`: every default
materialised, every number a float rounded to 6 decimals, keys sorted). Two plans that mean
the same thing have the same fingerprint. It is shown on the card and written to the audit
trail; it is **not** the stale-write guard (the document fingerprint is).

## 10. Gate wiring (T7, for reference)

`build_design` and `save_document` are `requires_confirmation: true`, both appear in
`_COMPLETE_PREVIEW_TOOLS` and `_DRY_RUN_TOOLS` (a complete dry-run result is required before
parking and again before execution; argument-only approval is refused). The card renders
`rows` (section 6) plus the image of the scratch result when the renderer provides one. The
tools are never auto-run in Build or Guide mode. Each tool call emits the data-collection
events defined in the event schema; no event carries paths, labels or design contents.

### `design.dry_run` (Solus builtin read, no card; ADR-046 item 6)

Registered beside `freecad.build_design` whenever that tool is live
(`agent/tools/design_dry_run.py`). Input: `build_design`'s input without `dry_run`. Solus code
forwards the call to the raw build tool with `dry_run: true` forced (the model cannot turn it
off), refuses any reply that is not a dry run, and returns only
`{plan_fingerprint, document, rows, metrics, warnings, next}` (result cap 12,000 characters). A
refused plan reaches SOL as the same INVALID_ARGS reason as the card path. The design brief's
procedure tells SOL to dry-run, fix interference and loose sketches, and only then call
`build_design`, which still parks the one card. SOLUSDEV-331 live finding: a parked card showed
1,154 mm³ of interference that SOL never saw.
