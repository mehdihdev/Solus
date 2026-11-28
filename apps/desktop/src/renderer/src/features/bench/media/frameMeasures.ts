/**
 * A camera's measures (SOLUSDEV-330 P5, bench-sessions.md §15): what the app computes from
 * the frames it captures, sent as ordinary telemetry packets from the camera part's device
 * key at the frame tap's rate. Pure: the pixels come in as buffers, the packet goes out as
 * the wire dict the media socket's `packets` message carries (`graph/codec.py:to_wire`).
 */
import type { PartViewChannel } from '../benchScreen.types'

/** The JSON sent; its own type, not `TelemetryPacket`, which adds `timestamp`. */
export type WirePacket = {
  schema_version: 1
  device_id: string
  ts_us: number
  seq: number
  values: Record<string, number>
  units: Record<string, string>
}

/** The stream measures of a camera (the server's `STREAM_MEASURES` but `closest_range`). */
export type Measure = 'frame_rate' | 'brightness' | 'scene_change' | 'frame_signature'

/** One tick's measures; `scene_change` is absent on the first tick. */
export type MeasureValues = Partial<Record<Measure, number>>

export const FRAME_TAP_HZ = 5
export const THUMB_WIDTH = 64
export const THUMB_HEIGHT = 36
export const SIGNATURE_SIDE = 64
/** 29 bits keep a signature under the rules' largest judged value (1e9). */
export const SIGNATURE_MASK = 0x1fffffff

const FM_MEASURES: readonly Measure[] = [
  'frame_rate',
  'brightness',
  'scene_change',
  'frame_signature'
]
const FM_UNITS: Readonly<Record<Measure, string>> = {
  frame_rate: 'Hz',
  brightness: '%',
  scene_change: '%',
  frame_signature: 'id'
}
const FM_FNV_OFFSET = 0x811c9dc5
const FM_FNV_PRIME = 0x01000193
const FM_ONE_SECOND_US = 1_000_000

function fmLuma(rgba: Uint8ClampedArray, offset: number): number {
  return 0.299 * rgba[offset] + 0.587 * rgba[offset + 1] + 0.114 * rgba[offset + 2]
}

/** 0..255 summed over `count` pixels, as a percentage with two decimals. */
function fmPercent(total: number, count: number): number {
  if (count === 0) return 0
  return Math.round((total / count / 255) * 10_000) / 100
}

/** BT.601 luma of RGBA pixels, in % (0..100), two decimals; an empty buffer reads 0. */
export function meanLuma(rgba: Uint8ClampedArray): number {
  const pixels = Math.floor(rgba.length / 4)
  let total = 0
  for (let pixel = 0; pixel < pixels; pixel += 1) total += fmLuma(rgba, pixel * 4)
  return fmPercent(total, pixels)
}

/** Mean |Δluma| between two thumbnails of one size, in %; null with no previous one. */
export function lumaChange(
  previous: Uint8ClampedArray | null,
  next: Uint8ClampedArray
): number | null {
  if (previous === null || previous.length !== next.length) return null
  const pixels = Math.floor(next.length / 4)
  let total = 0
  for (let pixel = 0; pixel < pixels; pixel += 1)
    total += Math.abs(fmLuma(next, pixel * 4) - fmLuma(previous, pixel * 4))
  return fmPercent(total, pixels)
}

/** FNV-1a 32 over the bytes, masked to 29 bits (0..536,870,911). */
export function frameSignature(luma: Uint8Array): number {
  let hash = FM_FNV_OFFSET
  for (const byte of luma) hash = Math.imul(hash ^ byte, FM_FNV_PRIME) >>> 0
  return (hash & SIGNATURE_MASK) >>> 0
}

/** Frames stamped within the second that ends at `nowUs` (one second ago excluded). */
export function framesInLastSecond(timestampsUs: readonly number[], nowUs: number): number {
  const since = nowUs - FM_ONE_SECOND_US
  return timestampsUs.filter((at) => at > since && at <= nowUs).length
}

/** A tick's values; a rate or change that is null (not measured yet) is left out. */
export function measureValues(input: {
  fps: number | null
  brightness: number
  change: number | null
  signature: number
}): MeasureValues {
  const values: MeasureValues = { brightness: input.brightness, frame_signature: input.signature }
  const rated = input.fps === null ? values : { frame_rate: input.fps, ...values }
  return input.change === null ? rated : { ...rated, scene_change: input.change }
}

/** The wire packet of one tick: each finite value under its name, with its unit. */
export function measurePacket(
  deviceId: string,
  atUs: number,
  seq: number,
  values: Readonly<MeasureValues>,
  names: Readonly<Record<Measure, string>>
): WirePacket {
  const sent = FM_MEASURES.filter((measure) => Number.isFinite(values[measure]))
  return {
    schema_version: 1,
    device_id: deviceId,
    ts_us: atUs,
    seq,
    values: Object.fromEntries(sent.map((measure) => [names[measure], values[measure] as number])),
    units: Object.fromEntries(sent.map((measure) => [names[measure], FM_UNITS[measure]]))
  }
}

function fmQuantityOf(name: string): string {
  return name.slice(name.lastIndexOf('.') + 1)
}

/** Each measure's name: the part's first declared channel whose text after its last dot
 * is the quantity, else the bare quantity. */
export function measureNames(channels: readonly PartViewChannel[]): Record<Measure, string> {
  const declared = channels.filter((channel) => channel.declared)
  const nameOf = (measure: Measure): string =>
    declared.find((channel) => fmQuantityOf(channel.name) === measure)?.name ?? measure
  return {
    frame_rate: nameOf('frame_rate'),
    brightness: nameOf('brightness'),
    scene_change: nameOf('scene_change'),
    frame_signature: nameOf('frame_signature')
  }
}
