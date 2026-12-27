// SOLUSDEV-252 S3: the OPTIONAL native key hook (docs/architecture/sol-window.md
// §5). `uiohook-napi` is an optionalDependency whose Linux arm64 "prebuild" is an
// x86-64 ELF and whose libuiohook is X11-only, so the platform gate comes first
// and every failure is a plain-language CapabilityState — never a throw.
//
// SOLUSDEV-342: the hook lives on its own thread. uiohook-napi 1.5.5 (the latest)
// waits for its hook thread with a bare uv_cond_wait; when a signal interrupts
// that wait (SIGCHLD from any child exiting) the caller takes the mutex the hook
// thread needs and then joins it — a deadlock that froze Electron main before the
// window existed. Signals normally go to the main thread, so a worker's wait is not
// interrupted, and if it ever is, only the worker is stuck. A utility process
// does not work here: libuiohook looks up each key on the process's main dispatch
// queue, which Electron drains in main only, so the first key press blocks the
// event tap.
import {
  staticCapabilities,
  type CapabilityState,
  type PlatformBasics
} from '../platform/capabilities'
import type { FromKeyHookWorker, KeyEdge, ToKeyHookWorker } from './keyHookWorker'

/** A healthy start takes well under a second. */
export const KEY_HOOK_START_LIMIT_MS = 5_000

export interface KeyHook {
  onCtrlDown(cb: () => void): void
  onCtrlUp(cb: () => void): void
  onOtherKeyDown(cb: () => void): void
  stop(): void
}

export interface KeyHookLoad {
  hook: KeyHook | null
  state: CapabilityState
}

/** The slice of worker_threads.Worker we touch. */
export interface KeyHookWorkerHandle {
  postMessage(message: ToKeyHookWorker): void
  on(event: 'message', cb: (message: FromKeyHookWorker) => void): unknown
  on(event: 'error', cb: (error: Error) => void): unknown
  on(event: 'exit', cb: (code: number) => void): unknown
}

interface HookListener {
  onEdge(edge: KeyEdge): void
  /** `why` is null once the hook runs, else a phrase saying why it does not. */
  onResult(why: string | null): void
}

export interface KeyHookThread {
  /** Start the hook; returns its stop. Throws only if no thread can be made. */
  start(listener: HookListener): () => void
  /** True once every command so far is answered; false if that takes over `limitMs`. */
  idle(limitMs: number): Promise<boolean>
  /** A command is unanswered right now: the thread is in native code, maybe for good. */
  busy(): boolean
}

const FALLBACK_HINT = 'use Ctrl+Shift+C circle mode and Ctrl+Shift+Space to open SOL.'

const unavailable = (why: string): CapabilityState => ({
  status: 'unavailable',
  message: `The native key hook ${why}; ${FALLBACK_HINT}`
})

/** One worker for the app's lifetime: the native module keeps process-wide state,
 *  so a restart must stop and start on the same thread, in order. */
export function createKeyHookThread(createWorker: () => KeyHookWorkerHandle): KeyHookThread {
  let worker: KeyHookWorkerHandle | null = null
  let current: { id: number; listener: HookListener } | null = null
  let nextId = 1
  let unanswered = 0
  let idleWaiters: (() => void)[] = []

  const answered = (count: number): void => {
    unanswered -= count
    if (unanswered > 0) return
    idleWaiters.forEach((resolve) => resolve())
    idleWaiters = []
  }

  const receive = (message: FromKeyHookWorker): void => {
    const listener = current?.id === message.id ? current.listener : null
    switch (message.type) {
      case 'started':
        listener?.onResult(null)
        return answered(1)
      case 'failed':
        listener?.onResult(message.why)
        return answered(1)
      case 'stopped':
        return answered(1)
      default:
        listener?.onEdge(message.type)
    }
  }

  const ensureWorker = (): KeyHookWorkerHandle => {
    if (worker) return worker
    const created = createWorker()
    const lost = (): void => {
      if (worker !== created) return
      worker = null
      current?.listener.onResult('stopped working')
      answered(unanswered)
    }
    created.on('message', receive)
    created.on('error', lost)
    created.on('exit', lost)
    worker = created
    return created
  }

  const send = (target: KeyHookWorkerHandle, message: ToKeyHookWorker): void => {
    unanswered += 1
    target.postMessage(message)
  }

  return {
    start(listener) {
      const target = ensureWorker()
      const id = nextId++
      current = { id, listener }
      send(target, { type: 'start', id })
      return () => {
        if (current?.id !== id) return
        current = null
        if (worker === target) send(target, { type: 'stop', id })
      }
    },
    busy: () => unanswered > 0,
    idle(limitMs) {
      if (unanswered === 0) return Promise.resolve(true)
      return new Promise((resolve) => {
        const timer = setTimeout(() => resolve(false), limitMs)
        idleWaiters = [
          ...idleWaiters,
          () => {
            clearTimeout(timer)
            resolve(true)
          }
        ]
      })
    }
  }
}

export interface LoadKeyHookOpts {
  thread: KeyHookThread
  /** The start's outcome, after this function returned. */
  onState(state: CapabilityState): void
  /** darwin: `systemPreferences.isTrustedAccessibilityClient(false)`. */
  isTrustedAccessibilityClient?: () => boolean
}

/** Never blocks: the hook starts on its thread and `onState` says how it went. */
export function loadKeyHook(basics: PlatformBasics, opts: LoadKeyHookOpts): KeyHookLoad {
  const posture = staticCapabilities(basics).hook
  if (posture.status === 'unavailable') return { hook: null, state: posture }
  if (basics.platform === 'darwin' && opts.isTrustedAccessibilityClient?.() !== true) {
    return { hook: null, state: posture } // needs-permission + the Accessibility deep link
  }
  const edges: Record<KeyEdge, () => void> = {
    ctrlDown: () => {},
    ctrlUp: () => {},
    otherKeyDown: () => {}
  }
  const limit = setTimeout(
    () => opts.onState(unavailable('is not responding')),
    KEY_HOOK_START_LIMIT_MS
  )
  let stopThread: () => void
  try {
    stopThread = opts.thread.start({
      onEdge: (edge) => edges[edge](),
      onResult: (why) => {
        clearTimeout(limit)
        opts.onState(why === null ? { status: 'available', message: '' } : unavailable(why))
      }
    })
  } catch {
    clearTimeout(limit)
    return { hook: null, state: unavailable('could not get a thread') }
  }
  return {
    hook: {
      onCtrlDown: (cb) => (edges.ctrlDown = cb),
      onCtrlUp: (cb) => (edges.ctrlUp = cb),
      onOtherKeyDown: (cb) => (edges.otherKeyDown = cb),
      stop: () => {
        clearTimeout(limit)
        stopThread()
      }
    },
    state: { status: 'unknown', message: 'The native key hook is starting.' }
  }
}
