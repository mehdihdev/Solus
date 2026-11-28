/**
 * The bench screen's client shapes (live-bench.md Appendix C). Types only.
 * The wire shapes mirror bench-sessions.md §13 (part views) and the link rows
 * of §7; `data/benchPartViewsApi.ts` decodes them strictly.
 */
import type { BenchChannelDisplay } from '../../lib/api/resources'
import type { CadLinkOut } from './twin/twin.types'

// ---- wire ---------------------------------------------------------------

export interface PartViewRange {
  min: number
  max: number
}

export type PartViewRole = 'primary' | 'diagnostic'

export interface PartViewChannel {
  name: string
  unit: string | null
  display: BenchChannelDisplay
  /** A display range, never a bound. */
  range: PartViewRange | null
  role: PartViewRole | null
  /** False: seen live, not in the part's config. */
  declared: boolean
  /** On an active session the caller sees. */
  live: boolean
}

export type PartViewBoundSlot = 'nominal' | 'warn' | 'limit' | 'rate'

export interface PartViewBound {
  slot: PartViewBoundSlot
  quantity: string | null
  /** Set for a per-channel measured band. */
  channel: string | null
  lo: number | null
  hi: number | null
  /** Slot `rate` only. */
  hz: number | null
  unit: string | null
  /** config | definition | scene | sim | measured | learned | derived */
  source: string
}

export type PartViewStatusKind =
  | 'connected'
  | 'not_connected'
  | 'identifying'
  | 'last_seen'
  | 'streaming'

export interface PartViewStatus {
  kind: PartViewStatusKind
  /** Kind `last_seen`: when the caller's machine last saw the part's device. */
  at: string | null
  /** The active session, visible to the caller, that carries the part. */
  session_id: string | null
}

export interface PartViewGroup {
  id: string
  name: string
}

export interface PartView {
  entity_id: string
  name: string
  model: string | null
  /** Its robot, else the part itself. */
  root_id: string
  robot_id: string | null
  robot_name: string | null
  robot_in_graph: boolean | null
  in_graph: boolean
  /** True: a Physical Robot that holds no part (a plain connection). */
  plain: boolean
  device_keys: string[]
  channels: PartViewChannel[]
  /** Slots `warn` and `limit`. */
  limits: PartViewBound[]
  /** Slots `nominal` and `rate`. */
  bands: PartViewBound[]
  status: PartViewStatus
  subassembly: PartViewGroup | null
  cad_node_id: string | null
  /**
   * The part's one link to a CAD node, live or broken (SOLUSDEV-330 P8, spec 1.10). The decoder
   * always sets it (absent reads null); optional so a view built by hand may leave it out.
   */
  cad_link?: CadLinkOut | null
  /** A list above was cut to its cap. */
  truncated: boolean
}

export interface PartViews {
  parts: PartView[]
  /** False: more rows matched than the route returns. */
  complete: boolean
}

export type SessionLinkCarrier = 'serial' | 'bus' | 'sim' | 'udp' | 'ssh' | 'local'
export type SessionLinkStatus = 'connected' | 'unreachable' | 'stale'

export type SessionClockState = 'host' | 'estimating' | 'aligned' | 'as_sent'
export type SessionClockBasis = 'wall' | 'since_boot' | 'recorded'
export type SessionClockStampedBy = 'host' | 'device' | 'unknown'

/** A link's clock as the session measures it (bench-sessions.md §7, `clock`). */
export interface SessionLinkClock {
  state: SessionClockState
  basis: SessionClockBasis
  stamped_by: SessionClockStampedBy
  offset_ms: number | null
  jitter_ms: number | null
  method: string | null
  measured_at: string | null
}

/** A robot computer's video encoder (P10 spec 1.6), and why its link left UDP (1.10). */
export type EncoderWord = 'hardware' | 'x264' | 'vp8'
export type LinkFallbackReason = 'udp_silent' | 'udp_stopped' | 'ssh_only' | 'no_cipher'

/** A robot link row's P10 keys (1.10); `error` is one of `LINK_ERRORS` or null. */
export interface SessionLinkFacts {
  late: number
  rejected: number
  fallback_reason: LinkFallbackReason | null
  error: string | null
  encoders: EncoderWord[]
  via_brain_id: string | null
}

/** One link row of a session. The decoder ignores the other SessionLinkOut keys (`error`, ...). */
export interface SessionLink {
  source: string
  device_ref: string | null
  label: string | null
  carrier: SessionLinkCarrier | null
  status: SessionLinkStatus
  rate_hz: number | null
  packets: number
  dropped: number | null
  lost_pct: number | null
  last_at: string | null
  resolved: boolean
  brain_id: string | null
  delay_ms: number | null
  resets: number
  wraps: number
  /** Null when the session has not measured it, or its row was not readable (unknown). */
  clock: SessionLinkClock | null
  /** Present only on a row that carries a P10 key. */
  facts?: SessionLinkFacts
}

export type SessionStreamKind = 'video' | 'scan' | 'points'
export type SessionStreamStatus = 'live' | 'ended'
export type SessionStreamEndReason = 'closed' | 'session_ended' | 'refused'

/** One stream of a session (bench-sessions.md §15). The decoder reads `clock` and `producer` and drops them. */
export interface SessionStream {
  stream_id: string
  part_id: string
  device_id: string
  kind: SessionStreamKind
  codec: string
  width: number | null
  height: number | null
  fps: number | null
  status: SessionStreamStatus
  started_at: string
  ended_at: string | null
  end_reason: SessionStreamEndReason | null
  /** Access units the run took (recording only), and their bytes. */
  units: number
  bytes: number
  /** A robot computer's stream (P10 1.10); absent on a P5 row. */
  facts?: {
    stamped_by: 'host' | 'device'
    brain_id: string | null
    encoder: EncoderWord | null
    encoder_cpu_pct: number | null
  }
}

/** The limit keys a camera or lidar window sets through the part's hardware config (decision 25). */
export type MeasureLimitKey =
  | 'frame_rate_min_hz'
  | 'brightness_min_pct'
  | 'brightness_max_pct'
  | 'closest_range_min_m'

// ---- derived kinds ------------------------------------------------------

export type WindowKind = 'actuator' | 'imu' | 'scalar' | 'camera' | 'lidar'

export type BenchWindowKind =
  | 'actuator'
  | 'imu'
  | 'scalar'
  | 'actuators'
  | 'camera'
  | 'cameras'
  | 'lidar'
  | 'scene'
  | 'topology'
  | 'datacheck'
  | 'raw'
  | 'run'
  | 'add'
  | 'twin'

export type BenchSpan = 2 | 3 | 4 | 6

export type DerivedWindow = 'topology' | 'datacheck' | 'raw'

// ---- the window model (live-bench.md Appendix A) ------------------------

/**
 * `cad` (from P8) is one CAD node, id the node's UUID, drawn as a root of the Digital twin: it
 * reaches no part and starts no session. `scene` is the retired Scene window: it still reads and
 * is drawn as nothing.
 */
export type BenchItemKind = 'robot' | 'part' | 'session' | 'scene' | 'cad'

export type BenchItemVia = 'menu' | 'show' | 'sol'

export interface BenchItem {
  id: string
  kind: BenchItemKind
  part_ids?: string[]
  via: BenchItemVia
  added_at: number
}

export interface BenchLayoutV1 {
  version: 1
  items: BenchItem[]
  picks: Record<string, string>
  adopted: string[]
  derived?: Partial<Record<DerivedWindow, number>>
  /** When the Digital twin window first appeared (from P8): it keeps its slot; cleared when it leaves. */
  twin_at?: number
}

/** The shell's "Show on Live Bench" hand-off; a `cad` request adds the CAD node's twin alone. */
export interface BenchAddRequest {
  id: string
  kind: 'robot' | 'part' | 'cad'
}

// ---- what the grid draws ------------------------------------------------

export interface BenchWindowGroup {
  id: string | null
  name: string
  partIds: string[]
}

export interface BenchWindowSpec {
  key: string
  kind: BenchWindowKind
  base: BenchSpan
  span: BenchSpan
  partIds: string[]
  slotAt: number
  groups?: BenchWindowGroup[]
  empty?: boolean
}

export interface BenchPart {
  partId: string
  itemId: string
  addedAt: number
  view: PartView
  kind: WindowKind
}

export type BenchView = { kind: 'live' } | { kind: 'run'; runId: string }

// ---- the data layer -----------------------------------------------------

export interface RingPoint {
  /** Date.parse(timestamp), ms. */
  t: number
  v: number
}

export interface RingSeries {
  points: readonly RingPoint[]
  lastArrival: number
  /** The unit the newest point arrived in, else null (the sample stated none). */
  unit?: string | null
}

export interface PartSignal {
  deviceId: string | null
  signal: string
  label: string
  unit: string | null
  display: BenchChannelDisplay
  range: PartViewRange | null
  role: PartViewRole | null
  live: boolean
  /** The `commanded_<q>` signal drawn under this one, else null. */
  commanded: string | null
}

// ---- finding tags -------------------------------------------------------

export type FindingTagName = `F${number}`

export interface TaggedFinding {
  id: string
  at: number
}
