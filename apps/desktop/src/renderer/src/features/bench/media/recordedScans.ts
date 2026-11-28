/**
 * A recorded lidar's scans (SOLUSDEV-330 P6; spec 1.15 "The scans route", 1.11 the stored layouts):
 * `GET …/bench/runs/{run}/sensors/{artifact}/scans?from_ms=&to_ms=` answers an `SSC1` body, read
 * as the frames route is (`recordedFrames.fetchSensorBody`). Times count from `summary.started_at`.
 *
 *     SSC1: b"SSC1", flags u8 (bit 0 truncated), kind u8 (1 polar, 2 points), 2 zero bytes; then
 *           per scan: length u32be (the bytes after it), capture_us i64be, the stored message:
 *           polar:  angle_min f32le, angle_increment f32le, count u32le, ranges f32le[count]
 *           points: count u32le, xyz f32le[3 x count]
 *
 * The body is untrusted: a wrong magic, a length past the body, a message whose own count is not
 * its length, more than 512 scans, 65,536 points a scan or 4 MiB refuse it whole. A scan's `at` is
 * its capture time in ms since the Unix epoch.
 */
import type { RunFileTransport } from '../sessions/runFiles'
import { MAX_SCAN_POINTS, type LidarScan } from '../windows/lidarScan'
import { fetchSensorBody, type RecordedFramesAsk } from './recordedFrames'

export interface RecordedScanBody {
  truncated: boolean
  kind: 'scan' | 'points'
  scans: LidarScan[]
}

const SC_MAGIC = [0x53, 0x53, 0x43, 0x31]
const SC_HEADER_BYTES = 8
const SC_LENGTH_BYTES = 4
const SC_CAPTURE_BYTES = 8
const SC_FLAG_TRUNCATED = 0x01
const SC_MAX_SCANS = 512
const SC_MAX_BYTES = 4 * 1024 * 1024 + SC_HEADER_BYTES
const SC_KINDS: Readonly<Record<number, RecordedScanBody['kind']>> = { 1: 'scan', 2: 'points' }
const SC_POLAR_HEAD = 12
const SC_POINTS_HEAD = 4
const SC_FLOAT = 4
const SC_US_PER_MS = 1000

/** The scans of one lidar segment of a run, as this person may see it. */
export function fetchRecordedScans(
  projectId: string,
  runId: string,
  artifactId: string,
  ask: RecordedFramesAsk,
  transport: RunFileTransport = {}
): Promise<ArrayBuffer> {
  return fetchSensorBody({ projectId, runId, artifactId, route: 'scans' }, ask, transport)
}

function scHeader(bytes: Uint8Array): Omit<RecordedScanBody, 'scans'> {
  if (bytes.length < SC_HEADER_BYTES) throw new Error('scans body: too short')
  if (bytes.length > SC_MAX_BYTES) throw new Error('scans body: too large')
  if (SC_MAGIC.some((b, i) => bytes[i] !== b)) throw new Error('scans body: wrong magic')
  const kind = SC_KINDS[bytes[5]]
  if (kind === undefined) throw new Error('scans body: unknown kind')
  if (bytes[6] !== 0 || bytes[7] !== 0) throw new Error('scans body: reserved bytes set')
  return { truncated: (bytes[4] & SC_FLAG_TRUNCATED) !== 0, kind }
}

/** `count` little-endian floats from `at`. */
function scFloats(view: DataView, at: number, count: number): Float32Array {
  const out = new Float32Array(count)
  for (let i = 0; i < count; i += 1) out[i] = view.getFloat32(at + i * SC_FLOAT, true)
  return out
}

/** The point count a message states, checked against its length and the bound. */
function scCount(view: DataView, at: number, length: number, head: number, per: number): number {
  if (length < head) throw new Error('scans body: message too short')
  const count = view.getUint32(at + head - SC_POINTS_HEAD, true)
  if (count > MAX_SCAN_POINTS) throw new Error('scans body: too many points')
  if (head + count * per * SC_FLOAT !== length) throw new Error('scans body: count is not length')
  return count
}

function scPolar(view: DataView, at: number, length: number, atMs: number): LidarScan {
  const count = scCount(view, at, length, SC_POLAR_HEAD, 1)
  const angleMin = view.getFloat32(at, true)
  const step = view.getFloat32(at + SC_FLOAT, true)
  const angles = Float32Array.from({ length: count }, (_, i) => angleMin + i * step)
  return { kind: 'scan', angles, ranges: scFloats(view, at + SC_POLAR_HEAD, count), at: atMs }
}

function scPoints(view: DataView, at: number, length: number, atMs: number): LidarScan {
  const count = scCount(view, at, length, SC_POINTS_HEAD, 3)
  return { kind: 'points', xyz: scFloats(view, at + SC_POINTS_HEAD, count * 3), at: atMs }
}

/** The scan at `at` and where the next one starts. */
function scScan(view: DataView, kind: RecordedScanBody['kind'], at: number): [LidarScan, number] {
  if (at + SC_LENGTH_BYTES > view.byteLength) throw new Error('scans body: cut length')
  const length = view.getUint32(at)
  const start = at + SC_LENGTH_BYTES
  if (length < SC_CAPTURE_BYTES || start + length > view.byteLength)
    throw new Error('scans body: length past the body')
  const captureUs = view.getBigInt64(start)
  if (captureUs < 0n || captureUs > BigInt(Number.MAX_SAFE_INTEGER))
    throw new Error('scans body: capture time out of range')
  const atMs = Number(captureUs) / SC_US_PER_MS
  const message = start + SC_CAPTURE_BYTES
  const size = length - SC_CAPTURE_BYTES
  const scan =
    kind === 'scan' ? scPolar(view, message, size, atMs) : scPoints(view, message, size, atMs)
  return [scan, start + length]
}

/** The scans of an SSC1 body, in order; anything malformed or past its bounds throws. */
export function decodeScanBody(body: ArrayBuffer): RecordedScanBody {
  const bytes = new Uint8Array(body)
  const { truncated, kind } = scHeader(bytes)
  const view = new DataView(body)
  const scans: LidarScan[] = []
  let at = SC_HEADER_BYTES
  while (at < bytes.length) {
    if (scans.length >= SC_MAX_SCANS) throw new Error('scans body: too many scans')
    const [scan, next] = scScan(view, kind, at)
    scans.push(scan)
    at = next
  }
  return { truncated, kind, scans }
}
