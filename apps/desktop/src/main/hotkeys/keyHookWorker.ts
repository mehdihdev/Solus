// The worker side of the native key hook (docs/architecture/sol-window.md §5).
// `uiohook-napi` start() and stop() block their caller, and start() can deadlock
// for good (SOLUSDEV-342), so they only ever run here, never on Electron main.
// The hook only observes; nothing is ever swallowed or injected, and only the
// three Ctrl edges below leave this thread — never a key code.

export type ToKeyHookWorker = { type: 'start' | 'stop'; id: number }

export type KeyEdge = 'ctrlDown' | 'ctrlUp' | 'otherKeyDown'

export type FromKeyHookWorker =
  | { type: 'started' | 'stopped' | KeyEdge; id: number }
  | { type: 'failed'; id: number; why: string }

export interface KeyHookPort {
  postMessage(message: FromKeyHookWorker): void
  on(event: 'message', cb: (message: ToKeyHookWorker) => void): unknown
}

interface KeyEvent {
  keycode: number
}

/** The slice of uiohook-napi we touch (dist/index.d.ts). */
interface UiohookModule {
  uIOhook: {
    on(event: 'keydown' | 'keyup', cb: (e: KeyEvent) => void): unknown
    removeListener(event: 'keydown' | 'keyup', cb: (e: KeyEvent) => void): unknown
    start(): void
    stop(): void
  }
  UiohookKey: { Ctrl: number; CtrlRight: number }
}

function isUiohookModule(m: unknown): m is UiohookModule {
  const mod = m as Partial<UiohookModule> | null
  return (
    typeof mod?.uIOhook?.on === 'function' &&
    typeof mod.uIOhook.removeListener === 'function' &&
    typeof mod.uIOhook.start === 'function' &&
    typeof mod.uIOhook.stop === 'function' &&
    typeof mod.UiohookKey?.Ctrl === 'number' &&
    typeof mod.UiohookKey.CtrlRight === 'number'
  )
}

/** Error class/code only — never a path, never the raw message. */
function reason(err: unknown): string {
  const e = err as { code?: unknown; name?: unknown } | null
  return typeof e?.code === 'string'
    ? e.code
    : typeof e?.name === 'string'
      ? e.name
      : 'unknown error'
}

/** Report Ctrl edges and chords; returns the release. */
function wire(mod: UiohookModule, report: (edge: KeyEdge) => void): () => void {
  const { Ctrl, CtrlRight } = mod.UiohookKey
  const isCtrl = (k: number): boolean => k === Ctrl || k === CtrlRight
  let ctrlHeld = false // X11 autorepeats keydown while held: dedupe to one edge
  const onKeyDown = (e: KeyEvent): void => {
    if (isCtrl(e.keycode)) {
      if (ctrlHeld) return
      ctrlHeld = true
      report('ctrlDown')
    } else if (ctrlHeld) report('otherKeyDown')
  }
  const onKeyUp = (e: KeyEvent): void => {
    if (!isCtrl(e.keycode) || !ctrlHeld) return
    ctrlHeld = false
    report('ctrlUp')
  }
  mod.uIOhook.on('keydown', onKeyDown)
  mod.uIOhook.on('keyup', onKeyUp)
  return () => {
    // SOLUSDEV-326: uIOhook is one shared emitter across restarts (wake,
    // unlock, the hotkeys setting). Listeners left on it kept firing the
    // stopped hook's summon, so one double-Ctrl hid and re-summoned the pill.
    mod.uIOhook.removeListener('keydown', onKeyDown)
    mod.uIOhook.removeListener('keyup', onKeyUp)
    try {
      mod.uIOhook.stop()
    } catch {
      // already stopped or the native side is gone: nothing left to release
    }
  }
}

/** Start the hook, or say in one phrase why it did not start. */
function start(
  load: () => unknown,
  report: (edge: KeyEdge) => void
): { release: () => void } | { why: string } {
  let mod: unknown
  try {
    mod = load()
  } catch (err) {
    return { why: `could not be loaded (${reason(err)})` }
  }
  if (!isUiohookModule(mod)) return { why: 'has an unexpected shape' }
  try {
    mod.uIOhook.start()
  } catch (err) {
    return { why: `could not start (${reason(err)})` }
  }
  return { release: wire(mod, report) }
}

/** Answer every command, in order: main counts the answers to know we are not stuck. */
export function serveKeyHook(port: KeyHookPort, load: () => unknown): void {
  let release: (() => void) | null = null
  port.on('message', ({ type, id }) => {
    release?.()
    release = null
    if (type === 'stop') return port.postMessage({ type: 'stopped', id })
    const result = start(load, (edge) => port.postMessage({ type: edge, id }))
    if ('why' in result) return port.postMessage({ type: 'failed', id, why: result.why })
    release = result.release
    port.postMessage({ type: 'started', id })
  })
}
