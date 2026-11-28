/**
 * The twin's client shapes (SOLUSDEV-330 P8, spec 1.3 to 1.6). Types only. They mirror the
 * server's `livebench/twin/twin_types.py` field for field, in camelCase; `twinApi.ts` decodes the
 * wire strictly into them. `CadLinkOut` is the one wire-cased shape: the part view carries it as
 * it carries every other field (`PartView.cad_link`).
 */

// ---- words (1.3) ----------------------------------------------------------

export type TwinRootKind = 'cad' | 'auto' | 'scene_model'
export type MeshStatus = 'queued' | 'ready' | 'refused'
/** Why a body has no ready mesh. */
export type TwinReason =
  | 'no_stored_geometry'
  | 'too_large'
  | 'too_detailed'
  | 'unreadable'
  | 'preparing'
  | 'connection_revoked'
  | 'no_geometry_here'
  | 'over_twin_cap'
  | 'not_in_workspace'
  | 'no_size'
export type JointKind = 'revolute' | 'prismatic'
export type BindingStatus = 'bound' | 'not_moved'
export type BindingReason =
  | 'no_joint_frame'
  | 'two_joints'
  | 'no_position_channel'
  | 'two_position_channels'
  | 'shared_joint'
  | 'two_cad_links'
  | 'zero_out_of_range'
export type ZeroState = 'not_confirmed' | 'set' | 'out_of_range'
export type CadLinkState = 'live' | 'broken'
/** A revoked connection breaks no link (the twin still draws). */
export type CadLinkReason = 'removed_from_cad' | 'link_retracted'

// ---- the twin read (1.4) --------------------------------------------------

export interface TwinRoot {
  /** The CAD node, or the robot for kind `scene_model`. */
  id: string
  name: string
  kind: TwinRootKind
  /** The robot a root of kind `auto` or `scene_model` belongs to. */
  robotId: string | null
  /** Set exactly when kind is `scene_model`. */
  sceneModelId: string | null
}

export interface TwinMeshRef {
  meshId: string
  /** The occurrence key inside the mesh JSON. */
  key: string
  status: MeshStatus
  triangles: number | null
}

export interface TwinBody {
  cadNodeId: string
  /** `''` for a pinned body whose CAD node is gone. */
  name: string
  rootId: string
  groupId: string | null
  /** The mate tree's parent; null: fixed to its root. */
  parentBody: string | null
  /** The moving mate whose child this body is. */
  jointId: string | null
  /** 16 floats, row-major, placed in its root's frame; translation in metres. */
  matrix: readonly number[]
  bboxMinM: readonly number[] | null
  bboxMaxM: readonly number[] | null
  mesh: TwinMeshRef | null
  /** Why there is no ready mesh; null when the mesh is ready. */
  reason: TwinReason | null
  /** The visible part linked to this body. */
  linkedPartId: string | null
}

export interface TwinJoint {
  /** The mates_with edge. */
  id: string
  kind: JointKind
  parentBody: string
  childBody: string
  /** Unit vector, root frame. */
  axis: readonly number[]
  /** Root frame, metres. */
  originM: readonly number[]
  /** True: the moving side follows the CAD's listing order. */
  fromMateOrder: boolean
}

export interface TwinGroup {
  id: string
  name: string
}

export interface TwinBinding {
  partId: string
  cadNodeId: string
  jointId: string | null
  /** The part's one position channel. */
  channel: string | null
  /** In the joint's twin unit: degrees (revolute) or millimetres (prismatic). */
  zero: number
  /** The part's twin_direction: the joint takes position times direction, then plus zero. */
  direction: 1 | -1
  zeroState: ZeroState
  /** The part's own limits, in the part's numbers; the desktop converts them with the point's unit. */
  lower: number | null
  upper: number | null
  status: BindingStatus
  /** Set exactly when the status is `not_moved`, or for `zero_out_of_range`. */
  reason: BindingReason | null
}

/** A broken link in the twin read (camelCase of `CadLinkOut`). */
export interface CadLink {
  state: CadLinkState
  cadNodeId: string
  /** The CAD node's name as last synced. */
  name: string
  reason: CadLinkReason | null
  brokenAt: string | null
}

/** The wire shape of a link, as the part view carries it (1.10). */
export interface CadLinkOut {
  state: CadLinkState
  cad_node_id: string
  name: string
  /** Set exactly when the state is `broken`. */
  reason: CadLinkReason | null
  broken_at: string | null
}

export interface Twin {
  roots: readonly TwinRoot[]
  /** In walk order; each listed once, under the first root that reaches it. */
  bodies: readonly TwinBody[]
  joints: readonly TwinJoint[]
  groups: readonly TwinGroup[]
  bindings: readonly TwinBinding[]
  /** Broken links only. */
  links: readonly CadLink[]
  /** The newest sync among the bodies' sources. */
  syncedAt: string | null
  /** Leaves past the 128 bodies a twin draws, named nowhere. */
  cut: number
  /** True only from the run pin read. */
  pinned: boolean
}

// ---- the add menu's CAD rows (1.5) ----------------------------------------

export interface CadNodeRow {
  id: string
  name: string
  kind: 'assembly' | 'part'
  sourceName: string
}

export interface CadNodes {
  nodes: readonly CadNodeRow[]
  more: boolean
}

// ---- mesh requests and the pin body (1.6) ---------------------------------

export interface MeshRequestResult {
  queued: number
  ready: number
  /** A row refused for this revision, or a node that cannot have one. */
  refused: number
}

/** The body of `PUT /bench/runs/{run_id}/twin`. */
export interface TwinPinRequest {
  roots: readonly string[]
  parts: readonly string[]
}

// ---- the mesh bytes (1.13) ------------------------------------------------

/** One occurrence's triangles: 9 numbers per triangle, metres, in the part's own frame. */
export interface TwinMeshPiece {
  vertices: readonly number[]
}

/** One element's mesh JSON: its occurrence keys, each with its triangles. */
export type TwinMeshJson = Readonly<Record<string, TwinMeshPiece>>
