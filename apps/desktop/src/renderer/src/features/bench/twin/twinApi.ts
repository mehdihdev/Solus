/**
 * The twin's client (SOLUSDEV-330 P8, spec 1.13 to 1.15; bench-scene.md "The Digital twin"):
 * the twin read, mesh requests and mesh bytes, the add menu's CAD rows and a run's pin. Every
 * answer is decoded strictly (the style of `runs/runDecoders.ts`): an unknown key or word, a list
 * past its bound, a non-finite number or a reference that names no row refuses the whole answer;
 * a decoded answer is a fresh camelCase copy of the wire. The twin reads the synced copy only.
 */
import {
  api,
  apiBaseUrl,
  apiToken,
  joinUrl,
  unwrapEnvelope,
  type ApiClient
} from '../../../lib/api/client'
import { ApiError } from '../../../lib/api/envelope.types'
import { benchWire, cadLinkCheck, type WireCheck } from '../data/benchPartViewsApi'
import type { CadNodes, MeshRequestResult, Twin, TwinMeshJson, TwinMeshPiece } from './twin.types'

const { isRecord, text, finite, count, flag, nullable, oneOf, uuid, instant, array, shape } =
  benchWire

// The bounds of spec 1.2, as the server holds them.
const MAX_ROOTS = 8
const MAX_PARTS = 64
const MAX_BODIES = 128
const MAX_GROUPS = 64
const MAX_TRIANGLES = 50_000
const NAME_MAX = 160
const KEY_MAX = 2048
const CHANNEL_MAX = 128
const CAD_NODES_MAX = 64
const CAD_QUERY_MAX = 120
const MESH_KEYS_MAX = 128
const NUMBERS_PER_TRIANGLE = 9
const MAX_VERTEX_NUMBERS = MAX_TRIANGLES * NUMBERS_PER_TRIANGLE
/** The child's output cap is 6 MiB; past 8 MiB of text the answer is not read. */
const MESH_TEXT_MAX = 8 * 1024 * 1024

const REASONS = [
  'no_stored_geometry',
  'too_large',
  'too_detailed',
  'unreadable',
  'preparing',
  'connection_revoked',
  'no_geometry_here',
  'over_twin_cap',
  'not_in_workspace',
  'no_size'
] as const
const BINDING_REASONS = [
  'no_joint_frame',
  'two_joints',
  'no_position_channel',
  'two_position_channels',
  'shared_joint',
  'two_cad_links',
  'zero_out_of_range'
] as const

/** Radians per unit (revolute) and metres per unit (prismatic); any other unit places nothing. */
export const TWIN_UNIT_FACTOR: Readonly<
  Record<'revolute' | 'prismatic', Readonly<Record<string, number>>>
> = { revolute: { deg: Math.PI / 180, rad: 1 }, prismatic: { m: 1, mm: 0.001, cm: 0.01 } }

// ---- the checks (the wire, snake_case, 1.4 to 1.6) -------------------------

const floats =
  (length: number): WireCheck =>
  (value) =>
    Array.isArray(value) && value.length === length && value.every(finite)
const atMost =
  (max: number): WireCheck =>
  (value) =>
    count(value) && (value as number) <= max
const name = text(NAME_MAX, 0)

const rootShape = shape({
  id: uuid,
  name,
  kind: oneOf('cad', 'auto', 'scene_model'),
  robot_id: nullable(uuid),
  scene_model_id: nullable(uuid)
})
/** A scene model's id exactly on a root of kind `scene_model`. */
const rootCheck: WireCheck = (value) => {
  if (!rootShape(value)) return false
  const root = value as { kind: unknown; scene_model_id: unknown }
  return (root.kind === 'scene_model') === (root.scene_model_id !== null)
}
const bodyCheck = shape({
  cad_node_id: uuid,
  name,
  root_id: uuid,
  group_id: nullable(uuid),
  parent_body: nullable(uuid),
  joint_id: nullable(uuid),
  matrix: floats(16),
  bbox_min_m: nullable(floats(3)),
  bbox_max_m: nullable(floats(3)),
  mesh: nullable(
    shape({
      mesh_id: uuid,
      key: text(KEY_MAX),
      status: oneOf('queued', 'ready', 'refused'),
      triangles: nullable(atMost(MAX_TRIANGLES))
    })
  ),
  reason: nullable(oneOf(...REASONS)),
  linked_part_id: nullable(uuid)
})
const jointCheck = shape({
  id: uuid,
  kind: oneOf('revolute', 'prismatic'),
  parent_body: uuid,
  child_body: uuid,
  axis: floats(3),
  origin_m: floats(3),
  from_mate_order: flag
})
const bindingShape = shape({
  part_id: uuid,
  cad_node_id: uuid,
  joint_id: nullable(uuid),
  channel: nullable(text(CHANNEL_MAX, 0)),
  zero: finite,
  direction: (value) => value === 1 || value === -1,
  zero_state: oneOf('not_confirmed', 'set', 'out_of_range'),
  lower: nullable(finite),
  upper: nullable(finite),
  status: oneOf('bound', 'not_moved'),
  reason: nullable(oneOf(...BINDING_REASONS))
})
/** A binding not moved says why; a bound one carries no reason but `zero_out_of_range`. */
const bindingCheck: WireCheck = (value) => {
  if (!bindingShape(value)) return false
  const { status, reason } = value as { status: unknown; reason: unknown }
  return status === 'not_moved'
    ? reason !== null
    : reason === null || reason === 'zero_out_of_range'
}
const twinShape = shape({
  roots: array(MAX_ROOTS, rootCheck),
  bodies: array(MAX_BODIES, bodyCheck),
  joints: array(MAX_BODIES, jointCheck),
  groups: array(MAX_GROUPS, shape({ id: uuid, name })),
  bindings: array(MAX_PARTS, bindingCheck),
  links: array(MAX_PARTS, cadLinkCheck),
  synced_at: nullable(instant),
  cut: count,
  pinned: flag
})
const cadNodesCheck = shape({
  nodes: array(
    CAD_NODES_MAX,
    shape({ id: uuid, name, kind: oneOf('assembly', 'part'), source_name: name })
  ),
  more: flag
})
const meshRequestCheck = shape({ queued: count, ready: count, refused: count })

const pieceCheck = shape({
  vertices: (value) =>
    Array.isArray(value) &&
    value.length > 0 &&
    value.length <= MAX_VERTEX_NUMBERS &&
    value.length % NUMBERS_PER_TRIANGLE === 0 &&
    value.every(finite)
})

const known =
  (ids: ReadonlySet<string>) =>
  (id: string | null): boolean =>
    id === null || ids.has(id)

/** Every body listed once, and every root, group, parent and joint a row names is in the answer. */
function referencesResolve(twin: Twin): boolean {
  const roots = new Set(twin.roots.map((root) => root.id))
  const bodies = new Set(twin.bodies.map((body) => body.cadNodeId))
  const group = known(new Set(twin.groups.map((row) => row.id)))
  const joint = known(new Set(twin.joints.map((row) => row.id)))
  const body = known(bodies)
  return (
    bodies.size === twin.bodies.length &&
    twin.bodies.every(
      (row) =>
        roots.has(row.rootId) && group(row.groupId) && body(row.parentBody) && joint(row.jointId)
    ) &&
    twin.joints.every((row) => bodies.has(row.parentBody) && bodies.has(row.childBody))
  )
}

/** `cad_node_id` → `cadNodeId`, `bbox_min_m` → `bboxMinM`. */
const camelKey = (key: string): string =>
  key.replace(/_([a-z])/g, (_, letter: string) => letter.toUpperCase())

/** A fresh copy of checked wire data with every key in camelCase (values, words included, kept). */
function camelized(value: unknown): unknown {
  if (Array.isArray(value)) return value.map(camelized)
  if (!isRecord(value)) return value
  return Object.fromEntries(
    Object.entries(value).map(([key, item]) => [camelKey(key), camelized(item)])
  )
}

function invalid(what: string): never {
  throw new Error(`Invalid twin ${what}; the bench could not read it safely.`)
}

/** The twin read (`TwinOut`), strictly: 1.2's bounds, 1.3's words, every reference resolved. */
export function decodeTwin(raw: unknown): Twin {
  if (!twinShape(raw)) return invalid('response')
  const twin = camelized(raw) as Twin
  return referencesResolve(twin) ? twin : invalid('response')
}

/**
 * One element's mesh JSON, strictly: at most 128 keys, each 9 finite numbers per triangle, at most
 * 50,000 triangles in all; `key`, when given, must be among them. (`fetchTwinMesh` decodes with no
 * key: it reads a mesh by its id, and the body's key is the caller's.)
 */
export function decodeTwinMesh(raw: unknown, key?: string): TwinMeshJson {
  if (!isRecord(raw)) return invalid('mesh')
  const entries = Object.entries(raw)
  const numbers = (piece: unknown): number => (piece as TwinMeshPiece).vertices.length
  if (
    entries.length === 0 ||
    entries.length > MESH_KEYS_MAX ||
    !entries.every(([occurrence, piece]) => text(KEY_MAX)(occurrence) && pieceCheck(piece)) ||
    entries.reduce((total, [, piece]) => total + numbers(piece), 0) > MAX_VERTEX_NUMBERS ||
    (key !== undefined && !Object.hasOwn(raw, key))
  )
    return invalid('mesh')
  return raw as TwinMeshJson
}

// ---- the calls -------------------------------------------------------------

const benchPath = (projectId: string): string => `/projects/${encodeURIComponent(projectId)}/bench`
const withQuery = (path: string, query: URLSearchParams): string =>
  query.size > 0 ? `${path}?${query.toString()}` : path
const runTwinPath = (projectId: string, runId: string): string =>
  `${benchPath(projectId)}/runs/${encodeURIComponent(runId)}/twin`

/** `GET /bench/twin`: the twin of these roots (CAD nodes and robots) and bench parts. */
export async function getTwin(
  projectId: string,
  roots: readonly string[],
  parts: readonly string[],
  client: ApiClient = api
): Promise<Twin> {
  const query = new URLSearchParams([
    ...roots.map((root): [string, string] => ['root', root]),
    ...parts.map((part): [string, string] => ['part', part])
  ])
  return decodeTwin(await client.request<unknown>(withQuery(`${benchPath(projectId)}/twin`, query)))
}

/** `POST /bench/twin/meshes`: asks for the meshes of these bodies; a 429 is the caller's to show. */
export async function requestTwinMeshes(
  projectId: string,
  cadNodeIds: readonly string[],
  client: ApiClient = api
): Promise<MeshRequestResult> {
  const answer = await client.request<unknown>(`${benchPath(projectId)}/twin/meshes`, {
    method: 'POST',
    body: { cad_node_ids: [...cadNodeIds] }
  })
  if (!meshRequestCheck(answer)) return invalid('mesh request response')
  const { queued, ready, refused } = answer as MeshRequestResult
  return { queued, ready, refused }
}

/** `GET /bench/cad-nodes`: the add menu's CAD rows whose name holds `query` (cut to 120). */
export async function getCadNodes(
  projectId: string,
  query: string,
  client: ApiClient = api
): Promise<CadNodes> {
  const q = Array.from(query).slice(0, CAD_QUERY_MAX).join('')
  const params = new URLSearchParams(q ? [['q', q]] : [])
  const answer = await client.request<unknown>(
    withQuery(`${benchPath(projectId)}/cad-nodes`, params)
  )
  return cadNodesCheck(answer) ? (camelized(answer) as CadNodes) : invalid('CAD nodes response')
}

/** `PUT /bench/runs/{run_id}/twin`: pins what the run draws; the server builds the twin itself. */
export async function putRunTwin(
  projectId: string,
  runId: string,
  roots: readonly string[],
  parts: readonly string[],
  client: ApiClient = api
): Promise<Twin> {
  return decodeTwin(
    await client.request<unknown>(runTwinPath(projectId, runId), {
      method: 'PUT',
      body: { roots: [...roots], parts: [...parts] }
    })
  )
}

/** `GET /bench/runs/{run_id}/twin`: the run's pin; null when it has none (404). */
export async function getRunTwin(
  projectId: string,
  runId: string,
  client: ApiClient = api
): Promise<Twin | null> {
  try {
    return decodeTwin(await client.request<unknown>(runTwinPath(projectId, runId)))
  } catch (error) {
    if (error instanceof ApiError && error.status === 404) return null
    throw error
  }
}

export interface TwinMeshTransport {
  signal?: AbortSignal
  fetchImpl?: typeof fetch
  getToken?: () => Promise<string | null>
  baseUrl?: string
}

function parsed(body: string): unknown {
  try {
    return JSON.parse(body)
  } catch {
    return null
  }
}

/**
 * `GET /bench/twin/meshes/{mesh_id}`: one mesh's bytes, read for a body's node (and its run, for a
 * pinned twin). Built like `sessions/runFiles.ts:fetchRunFile`; asks for no caching, since the
 * geometry is proprietary: the caller keeps the decoded mesh in memory only.
 */
export async function fetchTwinMesh(
  projectId: string,
  meshId: string,
  nodeId: string,
  runId: string | null,
  transport: TwinMeshTransport = {}
): Promise<TwinMeshJson> {
  const token = await (transport.getToken ?? apiToken)()
  const headers: Record<string, string> = {}
  if (token) headers.Authorization = `Bearer ${token}`
  const query = new URLSearchParams([['node', nodeId]])
  if (runId !== null) query.append('run', runId)
  const path = withQuery(`${benchPath(projectId)}/twin/meshes/${encodeURIComponent(meshId)}`, query)
  const res = await (transport.fetchImpl ?? globalThis.fetch)(
    joinUrl(transport.baseUrl ?? apiBaseUrl, path),
    { headers, signal: transport.signal, cache: 'no-store' }
  )
  const body = await res.text()
  if (!res.ok) return unwrapEnvelope<never>(res.status, parsed(body))
  if (body.length > MESH_TEXT_MAX) return invalid('mesh')
  return decodeTwinMesh(parsed(body))
}
