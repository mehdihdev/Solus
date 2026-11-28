// SOLUSDEV-330 P5C: this computer's cameras, read from sysfs the way
// onboarding's lister reads them (livebench/hardware/cameras.py) and nothing
// more. Fixed paths under the given root only: `class/video4linux/video*` and
// the USB device above each node. No shell, no subprocess, no device opened,
// no path from the renderer. Every count, depth and read is bounded; every
// string from a device is untrusted. The serial never leaves this module's
// answer (`answerOf`), and a camera no asked binding claims is only counted.
import { constants, open, readdir, realpath, stat } from 'node:fs/promises'
import type { CameraHere, CamerasHereAnswer, CamerasHereAsk } from './cameraPorts.types'

export const CP_BINDINGS_MAX = 32
export const CP_CAMERAS_MAX = 16
export const CP_NODES_MAX = 64
export const CP_ATTR_BYTES = 256
/** The serial's own bound: 128 characters of UTF-8 and a newline; a read that fills it is no
 *  serial, so a cut value is never compared. Also the hard maximum of every read. */
export const CP_SERIAL_BYTES = 4 * 128 + 2
export const CP_NAME_MAX = 64
export const CP_PARENT_DEPTH = 16
export const CP_PORT_PREFIX = 'port-'
export const CP_BINDING = /^[^/\s\p{C}]{1,128}$/u
export const CP_PORT = /^\d{1,3}-\d{1,3}(?:\.\d{1,3}){0,6}$/
const CP_NODE = /^video(\d{1,4})$/
const CP_HEX4 = /^[0-9a-f]{4}$/
const CP_CONTROL = /\p{C}/gu
/** Python's `str.isspace` set (what onboarding's `.strip()` removes): JS `trim()` differs, it
 *  keeps \x1c-\x1f and \x85 and removes U+FEFF. */
const CP_PY_SPACE =
  '\\t\\n\\v\\f\\r\\x1c-\\x20\\x85\\xa0\\u1680\\u2000-\\u200a\\u2028\\u2029\\u202f\\u205f\\u3000'
const CP_PY_STRIP = new RegExp(`^[${CP_PY_SPACE}]+|[${CP_PY_SPACE}]+$`, 'gu')
const CP_CLASS_DIR = 'class/video4linux'
const CP_ASK_KEYS: ReadonlySet<string> = new Set(['bindings', 'fresh'])
const CP_MISSING: ReadonlySet<unknown> = new Set(['ENOENT', 'ENOTDIR'])
/** Read-only, never through a final symlink, never blocking on a FIFO. */
const CP_OPEN_FLAGS = constants.O_RDONLY | constants.O_NOFOLLOW | constants.O_NONBLOCK

export interface SysfsReader {
  /** Entry names; [] when missing. */
  list(dir: string): Promise<string[]>
  /** realpath; null on any error. */
  resolve(path: string): Promise<string | null>
  /** At most maxBytes; null when missing or unreadable. */
  read(path: string, maxBytes: number): Promise<string | null>
  isFile(path: string): Promise<boolean>
}

export interface CameraFact {
  name: string
  vidPid: string | null
  port: string
  serial: string | null
  lowest: number
  /** The read stopped at a bound (more than CP_NODES_MAX nodes or CP_CAMERAS_MAX cameras): a
   *  camera of the same label may be left uncounted. The same on every fact of one read. */
  listCut: boolean
}

interface CpNode {
  num: number
  name: string
  real: string
}

const cpCode = (err: unknown): unknown =>
  typeof err === 'object' && err !== null ? (err as { code?: unknown }).code : undefined

async function cpBoundedRead(path: string, maxBytes: number): Promise<string | null> {
  const bound = Math.max(0, Math.min(maxBytes, CP_SERIAL_BYTES))
  const handle = await open(path, CP_OPEN_FLAGS).catch(() => null)
  if (handle === null) return null
  try {
    const buffer = Buffer.alloc(bound)
    const { bytesRead } = await handle.read(buffer, 0, bound, 0)
    return buffer.toString('utf8', 0, bytesRead)
  } catch {
    return null
  } finally {
    await handle.close().catch(() => undefined)
  }
}

/** The real reader: `node:fs/promises` only. */
export const nodeSysfs: SysfsReader = {
  list: async (dir) => {
    try {
      return await readdir(dir)
    } catch (err) {
      if (CP_MISSING.has(cpCode(err))) return []
      throw err
    }
  },
  resolve: (path) => realpath(path).catch(() => null),
  read: cpBoundedRead,
  isFile: (path) =>
    stat(path).then(
      (s) => s.isFile(),
      () => false
    )
}

/** Strictly below `root`, with no `.` or `..` segment. */
function cpUnder(root: string, path: string): boolean {
  if (!path.startsWith(`${root}/`)) return false
  return !path
    .slice(root.length + 1)
    .split('/')
    .some((segment) => segment === '.' || segment === '..' || segment === '')
}

const cpParent = (path: string): string => path.slice(0, path.lastIndexOf('/'))
const cpBase = (path: string): string => path.slice(path.lastIndexOf('/') + 1)
const cpFirstLine = (raw: string): string => raw.split('\n', 1)[0] ?? ''

/** The video nodes, lowest first, at most CP_NODES_MAX, each resolving under the root; `cut`
 *  when there were more. */
async function cpNodes(fs: SysfsReader, root: string): Promise<{ nodes: CpNode[]; cut: boolean }> {
  const classDir = `${root}/${CP_CLASS_DIR}`
  const numbered = (await fs.list(classDir))
    .flatMap((name) => {
      const match = CP_NODE.exec(name)
      return match ? [{ name, num: Number(match[1]) }] : []
    })
    .sort((a, b) => a.num - b.num)
  const nodes: CpNode[] = []
  for (const node of numbered.slice(0, CP_NODES_MAX)) {
    const real = await fs.resolve(`${classDir}/${node.name}`)
    if (real !== null && cpUnder(root, real)) nodes.push({ ...node, real })
  }
  return { nodes, cut: numbered.length > CP_NODES_MAX }
}

/** The nearest ancestor holding `idVendor`, at most CP_PARENT_DEPTH levels, never the root. */
async function cpUsbDir(fs: SysfsReader, root: string, path: string): Promise<string | null> {
  let dir = cpParent(path)
  for (let level = 0; level < CP_PARENT_DEPTH && cpUnder(root, dir); level += 1) {
    if (await fs.isFile(`${dir}/idVendor`)) return dir
    dir = cpParent(dir)
  }
  return null
}

/** One attribute file: read only when it resolves to a regular file under the root. */
async function cpAttr(
  fs: SysfsReader,
  root: string,
  path: string,
  maxBytes = CP_ATTR_BYTES
): Promise<string | null> {
  const real = await fs.resolve(path)
  if (real === null || !cpUnder(root, real) || !(await fs.isFile(real))) return null
  return fs.read(real, maxBytes)
}

function cpCleanName(raw: string | null): string {
  const line = cpFirstLine(raw ?? '').replace(CP_CONTROL, '')
  return Array.from(line).slice(0, CP_NAME_MAX).join('').trim()
}

/** As onboarding's `_serial_of`: the whole file stripped, one binding token, not a port. A read
 *  that fills the bound (decoding never shrinks it) may be cut: no serial. */
function cpSerial(raw: string | null): string | null {
  if (raw === null || Buffer.byteLength(raw, 'utf8') >= CP_SERIAL_BYTES) return null
  const serial = raw.replace(CP_PY_STRIP, '')
  return CP_BINDING.test(serial) && !serial.startsWith(CP_PORT_PREFIX) ? serial : null
}

/** How both sides compare a label: every whitespace run one space (the renderer's `labelKey`). */
const cpLabelKey = (label: string | null): string | null =>
  label === null ? null : label.replace(/\s+/gu, ' ')

function cpHex(raw: string | null): string | null {
  const hex = (raw ?? '').trim().toLowerCase()
  return CP_HEX4.test(hex) ? hex : null
}

async function cpFact(
  fs: SysfsReader,
  root: string,
  usb: string,
  nodes: readonly CpNode[]
): Promise<Omit<CameraFact, 'listCut'> | null> {
  const port = cpBase(usb)
  const lowest = nodes[0]
  if (lowest === undefined || !CP_PORT.test(port)) return null
  const [name, serial, vendor, product] = await Promise.all([
    cpAttr(fs, root, `${lowest.real}/name`),
    cpAttr(fs, root, `${usb}/serial`, CP_SERIAL_BYTES),
    cpAttr(fs, root, `${usb}/idVendor`),
    cpAttr(fs, root, `${usb}/idProduct`)
  ])
  const vid = cpHex(vendor)
  const pid = cpHex(product)
  return {
    name: cpCleanName(name),
    vidPid: vid !== null && pid !== null ? `${vid}:${pid}` : null,
    port,
    serial: cpSerial(serial),
    lowest: lowest.num
  }
}

/** USB cameras, one per USB device, ordered by their lowest node, at most CP_CAMERAS_MAX.
 *  [] when the root or its video4linux directory is missing. */
export async function readCameraFacts(fs: SysfsReader, sysRoot: string): Promise<CameraFact[]> {
  const root = await fs.resolve(sysRoot)
  if (root === null) return []
  const groups = new Map<string, CpNode[]>()
  const read = await cpNodes(fs, root)
  for (const node of read.nodes) {
    const usb = await cpUsbDir(fs, root, node.real)
    if (usb !== null) groups.set(usb, [...(groups.get(usb) ?? []), node])
  }
  const facts: Omit<CameraFact, 'listCut'>[] = []
  let listCut = read.cut
  for (const [usb, nodes] of groups) {
    if (facts.length >= CP_CAMERAS_MAX) {
      listCut = true
      break
    }
    const fact = await cpFact(fs, root, usb, nodes)
    if (fact !== null) facts.push(fact)
  }
  return facts.map((fact) => ({ ...fact, listCut }))
}

/** Indexes of the bindings this camera answers (1.3): `port-<p>` by port, any other by serial. */
export function claimsOf(fact: CameraFact, bindings: readonly string[]): number[] {
  return bindings.flatMap((binding, index) => {
    const byPort = binding.startsWith(CP_PORT_PREFIX)
    const claims = byPort
      ? binding.slice(CP_PORT_PREFIX.length) === fact.port
      : fact.serial === binding
    return claims ? [index] : []
  })
}

const cpLabelOf = (fact: CameraFact): string | null =>
  fact.name && fact.vidPid ? `${fact.name} (${fact.vidPid})` : null

/** What crosses to the renderer: label, port and claims of the claimed cameras, how many cameras
 *  present carry each one's label (`sameLabel`, a count only), and a count of the rest. */
export function answerOf(
  facts: readonly CameraFact[],
  bindings: readonly string[]
): CamerasHereAnswer {
  const keys = facts.map((fact) => cpLabelKey(cpLabelOf(fact)))
  const cameras: CameraHere[] = facts.flatMap((fact, k) => {
    const claims = claimsOf(fact, bindings)
    if (claims.length === 0) return []
    const counted = keys.filter((key) => key === keys[k]).length
    // a cut list may hold the twin past its bound: then at least 2, so the person is asked
    const sameLabel = fact.listCut ? Math.max(counted, 2) : counted
    return [{ label: cpLabelOf(fact), port: fact.port, claims, sameLabel }]
  })
  return { ok: true, cameras, unclaimed: facts.length - cameras.length }
}

function cpIsPlain(value: unknown): value is Record<string, unknown> {
  if (typeof value !== 'object' || value === null || Array.isArray(value)) return false
  const proto: unknown = Object.getPrototypeOf(value)
  return proto === Object.prototype || proto === null
}

function cpBindings(value: unknown): string[] | null {
  if (!Array.isArray(value) || value.length > CP_BINDINGS_MAX) return null
  const valid = value.every((b): b is string => typeof b === 'string' && CP_BINDING.test(b))
  return valid ? [...(value as string[])] : null
}

/** The renderer's ask, or null (refused): `{ bindings, fresh? }` and nothing else. */
export function parseAsk(input: unknown): CamerasHereAsk | null {
  if (!cpIsPlain(input)) return null
  const keys = Object.keys(input)
  if (!keys.includes('bindings') || keys.some((key) => !CP_ASK_KEYS.has(key))) return null
  const bindings = cpBindings(input['bindings'])
  if (bindings === null) return null
  if (!keys.includes('fresh')) return { bindings }
  return input['fresh'] === true ? { bindings, fresh: true } : null
}
