// SOLUSDEV-330 P5C: decision 24's permission handlers first, unchanged; then ONE channel,
// `bench:cameras:here`: which of this computer's cameras answer the bindings the main window's
// bench page holds. Sender-gated, no path or free text in, bounded (a read per 500 ms, 100 ms
// fresh, one in flight; 64 distinct bindings a minute), `unsupported` off Linux, never throws.
import { isAppRendererUrl } from '../diagnostics/diagnosticsIpc'
import { isFromWindow } from '../senderGate'
import { installCameraPermission, type CameraPermissionDeps } from './cameraPermission'
import {
  answerOf,
  nodeSysfs,
  parseAsk,
  readCameraFacts,
  type CameraFact,
  type SysfsReader
} from './cameraPorts'
import { CAMERAS_HERE_CHANNEL, type CamerasHereAnswer } from './cameraPorts.types'

export const CP_REUSE_MS = 500
export const CP_FRESH_MS = 100
export const CP_ASKED_MAX = 64
export const CP_ASK_WINDOW_MS = 60_000
const BM_SYS_ROOT = '/sys'
const BM_CODE = /^E[A-Z]{1,15}$/

type BenchPermissionSession = Pick<
  Electron.Session,
  'setPermissionRequestHandler' | 'setPermissionCheckHandler'
>
type BmRefusal = Extract<CamerasHereAnswer, { ok: false }>['reason']

export interface BenchMediaDeps extends CameraPermissionDeps {
  platform?: NodeJS.Platform // process.platform
  sysRoot?: string // '/sys'; tests only pass another
  sysfs?: SysfsReader // nodeSysfs
  now?: () => number // Date.now
  warn?: (line: string) => void // console.warn, as the main process already logs
}

type BmRead = { started: number; facts: Promise<CameraFact[] | null>; settled: boolean }
type BmBudget = { start: number; seen: ReadonlySet<string> }

const bmNo = (reason: BmRefusal): CamerasHereAnswer => ({ ok: false, reason })

function bmCodeOf(err: unknown): string {
  const code = typeof err === 'object' && err !== null ? (err as { code?: unknown }).code : null
  return typeof code === 'string' && BM_CODE.test(code) ? code : 'error'
}

/** The main window's contents, its top frame, at the app's renderer URL. */
export function benchSenderAllowed(
  event: Pick<Electron.IpcMainInvokeEvent, 'sender' | 'senderFrame'>,
  deps: CameraPermissionDeps
): boolean {
  try {
    const main = deps.mainContents()
    if (main === null || !isFromWindow(event.sender, { webContents: main })) return false
    const frame = event.senderFrame
    return (
      frame !== null && frame === main.mainFrame && isAppRendererUrl(frame.url, deps.rendererBase())
    )
  } catch {
    return false // a disposed frame or window: no legitimate sender
  }
}

/** The channel's state: the last read (shared in flight, reused briefly) and the ask budget. */
class BmCamerasHere {
  private last: BmRead | null = null
  private budget: BmBudget | null = null
  private readonly now: () => number
  private readonly warn: (line: string) => void

  constructor(private readonly deps: BenchMediaDeps) {
    this.now = deps.now ?? Date.now
    this.warn = deps.warn ?? ((line): void => console.warn(line))
  }

  async answer(event: Electron.IpcMainInvokeEvent, input: unknown): Promise<CamerasHereAnswer> {
    if (!benchSenderAllowed(event, this.deps)) return bmNo('refused')
    if ((this.deps.platform ?? process.platform) !== 'linux') return bmNo('unsupported')
    const ask = parseAsk(input)
    if (ask === null || !this.spend(ask.bindings)) return bmNo('refused')
    const facts = await this.facts(ask.fresh === true)
    return facts === null ? bmNo('unreadable') : answerOf(facts, ask.bindings)
  }

  /** Each distinct binding counts once per window; the ask that crosses the bound is refused whole. */
  private spend(bindings: readonly string[]): boolean {
    const t = this.now()
    const open = this.budget !== null && t - this.budget.start < CP_ASK_WINDOW_MS
    const current =
      open && this.budget !== null ? this.budget : { start: t, seen: new Set<string>() }
    const seen = new Set([...current.seen, ...bindings])
    if (seen.size > CP_ASKED_MAX) return false
    this.budget = { start: current.start, seen }
    return true
  }

  private facts(fresh: boolean): Promise<CameraFact[] | null> {
    const t = this.now()
    const last = this.last
    const reuse = fresh ? CP_FRESH_MS : CP_REUSE_MS
    if (last !== null && (!last.settled || t - last.started < reuse)) return last.facts
    const facts: Promise<CameraFact[] | null> = readCameraFacts(
      this.deps.sysfs ?? nodeSysfs,
      this.deps.sysRoot ?? BM_SYS_ROOT
    ).then(
      (value) => {
        if (this.last?.facts === facts) this.last = { ...this.last, settled: true }
        return value
      },
      (err: unknown) => {
        if (this.last?.facts === facts) this.last = null
        this.warn(`[bench] the camera list could not be read (${bmCodeOf(err)})`)
        return null
      }
    )
    this.last = { started: t, facts, settled: false }
    return facts
  }
}

/** Decision 24's handlers FIRST (unchanged), then the one camera-list channel. */
export function installBenchMedia(
  session: BenchPermissionSession,
  ipc: Pick<Electron.IpcMain, 'handle'>,
  deps: BenchMediaDeps
): void {
  installCameraPermission(session, {
    mainContents: deps.mainContents,
    rendererBase: deps.rendererBase
  })
  const here = new BmCamerasHere(deps)
  ipc.handle(CAMERAS_HERE_CHANNEL, (event, input: unknown) =>
    here.answer(event, input).catch(() => bmNo('unreadable'))
  )
}
