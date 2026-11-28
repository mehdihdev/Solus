/**
 * The part-views read (`GET /bench/part-views`, bench-sessions.md §13): the one status source of
 * the add menu, the picker and the windows. The response is decoded strictly: an unknown key, a
 * list past its cap or a value outside its type refuses the whole read.
 */
import { api } from '../../../lib/api/client'
import type { BenchChannelDisplay } from '../../../lib/api/resources'
import type { PartViews } from '../benchScreen.types'
import { withinCodePoints } from './benchText'

export type WireCheck = (value: unknown) => boolean

const isRecord = (value: unknown): value is Record<string, unknown> =>
  typeof value === 'object' && value !== null && !Array.isArray(value)
/** A string of `min` to `max` code points, counted as the server counts (an emoji is one). */
const text =
  (max: number, min = 1): WireCheck =>
  (value) =>
    withinCodePoints(value, max, min)
const finite: WireCheck = (value) => typeof value === 'number' && Number.isFinite(value)
const count: WireCheck = (value) =>
  typeof value === 'number' && Number.isSafeInteger(value) && value >= 0
const flag: WireCheck = (value) => typeof value === 'boolean'
const nullable =
  (check: WireCheck): WireCheck =>
  (value) =>
    value === null || check(value)
const oneOf =
  (...items: readonly unknown[]): WireCheck =>
  (value) =>
    items.includes(value)
const uuid: WireCheck = (value) =>
  typeof value === 'string' && /^[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}$/i.test(value)
const instant: WireCheck = (value) =>
  typeof value === 'string' && value.length <= 40 && Number.isFinite(Date.parse(value))
const array =
  (max: number, check: WireCheck): WireCheck =>
  (value) =>
    Array.isArray(value) && value.length <= max && value.every(check)
/** Every listed key passes its check and no other key is present. */
const shape =
  (fields: Record<string, WireCheck>): WireCheck =>
  (value) =>
    isRecord(value) &&
    Object.keys(value).every((key) => Object.hasOwn(fields, key)) &&
    Object.entries(fields).every(([key, check]) => check(value[key]))

/** The strict checks the bench's REST decoders are built from (the style of `runs/runDecoders.ts`). */
export const benchWire = {
  isRecord,
  text,
  finite,
  count,
  flag,
  nullable,
  oneOf,
  uuid,
  instant,
  array,
  shape
} as const

const MAX_PARTS = 256
const MAX_CHANNELS = 64
const MAX_BOUNDS = 64
const MAX_DEVICE_KEYS = 8
const DISPLAYS: readonly BenchChannelDisplay[] = [
  'plot',
  'angle',
  'orientation',
  'video',
  'scan',
  'points',
  'state',
  'text'
]

const channelCheck = shape({
  name: text(128),
  unit: nullable(text(32, 0)),
  display: oneOf(...DISPLAYS),
  range: nullable(shape({ min: finite, max: finite })),
  role: nullable(oneOf('primary', 'diagnostic')),
  declared: flag,
  live: flag
})
const boundCheck = shape({
  slot: oneOf('nominal', 'warn', 'limit', 'rate'),
  quantity: nullable(text(32, 0)),
  channel: nullable(text(128, 0)),
  lo: nullable(finite),
  hi: nullable(finite),
  hz: nullable(finite),
  unit: nullable(text(32, 0)),
  source: text(32)
})
const cadLinkShape = shape({
  state: oneOf('live', 'broken'),
  cad_node_id: uuid,
  name: text(160, 0),
  reason: nullable(oneOf('removed_from_cad', 'link_retracted')),
  broken_at: nullable(instant)
})
/** A part's link to a CAD node (spec 1.10): a reason exactly when it is broken. */
export const cadLinkCheck: WireCheck = (value) => {
  if (!cadLinkShape(value)) return false
  const link = value as { state: unknown; reason: unknown }
  return (link.state === 'broken') === (link.reason !== null)
}
const statusCheck = shape({
  kind: oneOf('connected', 'not_connected', 'identifying', 'last_seen', 'streaming'),
  at: nullable(instant),
  session_id: nullable(uuid)
})
const partCheck = shape({
  entity_id: uuid,
  name: text(160),
  model: nullable(text(128, 0)),
  root_id: uuid,
  robot_id: nullable(uuid),
  robot_name: nullable(text(160, 0)),
  robot_in_graph: nullable(flag),
  in_graph: flag,
  plain: flag,
  device_keys: array(MAX_DEVICE_KEYS, text(256)),
  channels: array(MAX_CHANNELS, channelCheck),
  limits: array(MAX_BOUNDS, boundCheck),
  bands: array(MAX_BOUNDS, boundCheck),
  status: statusCheck,
  subassembly: nullable(shape({ id: uuid, name: text(160) })),
  cad_node_id: nullable(uuid),
  /** Absent on a server before SOLUSDEV-330 P8; read as null. */
  cad_link: (value) => value === undefined || nullable(cadLinkCheck)(value),
  truncated: flag
})
const viewsCheck = shape({ parts: array(MAX_PARTS, partCheck), complete: flag })

export function decodePartViews(value: unknown): PartViews {
  if (!viewsCheck(value))
    throw new Error('Invalid part views response; the bench could not read it safely.')
  const views = value as PartViews
  return {
    ...views,
    parts: views.parts.map((part) => ({ ...part, cad_link: part.cad_link ?? null }))
  }
}

/** Every hardware part the caller can see; `roots` narrows it to those robots or parts. */
export async function fetchPartViews(
  projectId: string,
  roots: readonly string[] = []
): Promise<PartViews> {
  const query = new URLSearchParams(roots.map((root) => ['root_id', root]))
  const path = `/projects/${encodeURIComponent(projectId)}/bench/part-views`
  return decodePartViews(
    await api.request<unknown>(roots.length > 0 ? `${path}?${query.toString()}` : path)
  )
}
