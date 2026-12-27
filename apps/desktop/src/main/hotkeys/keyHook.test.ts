import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import {
  createKeyHookThread,
  KEY_HOOK_START_LIMIT_MS,
  loadKeyHook,
  type KeyHookLoad,
  type KeyHookThread,
  type KeyHookWorkerHandle
} from './keyHook'
import type { FromKeyHookWorker, ToKeyHookWorker } from './keyHookWorker'
import type { CapabilityState, PlatformBasics } from '../platform/capabilities'

const X11_X64: PlatformBasics = { platform: 'linux', arch: 'x64', session: 'x11' }
const MAC: PlatformBasics = { platform: 'darwin', arch: 'arm64', session: 'macos' }

/** A worker that says nothing on its own: exactly what a deadlocked start() looks like. */
class FakeWorker implements KeyHookWorkerHandle {
  readonly posted: ToKeyHookWorker[] = []
  private readonly handlers = new Map<string, (arg: never) => void>()
  postMessage(m: ToKeyHookWorker): void {
    this.posted.push(m)
  }
  on(event: string, cb: (arg: never) => void): void {
    this.handlers.set(event, cb)
  }
  say(m: FromKeyHookWorker): void {
    this.handlers.get('message')?.(m as never)
  }
  die(): void {
    this.handlers.get('error')?.(new Error('boom') as never)
    this.handlers.get('exit')?.(1 as never)
  }
}

interface Setup {
  workers: FakeWorker[]
  thread: KeyHookThread
  states: CapabilityState[]
  load(): KeyHookLoad
}

function setup(): Setup {
  const workers: FakeWorker[] = []
  const thread = createKeyHookThread(() => {
    const worker = new FakeWorker()
    workers.push(worker)
    return worker
  })
  const states: CapabilityState[] = []
  return {
    workers,
    thread,
    states,
    load: () => loadKeyHook(X11_X64, { thread, onState: (s) => void states.push(s) })
  }
}

beforeEach(() => void vi.useFakeTimers())
afterEach(() => void vi.useRealTimers())

describe('loadKeyHook (docs/architecture/sol-window.md §5)', () => {
  registerStartTests()
  registerStopAndQuitTests()
  registerPlatformTests()
})

function registerStartTests(): void {
  it('returns at once while the start is still running, then reports it available', () => {
    const s = setup()
    const { hook, state } = s.load()
    expect(hook).not.toBeNull()
    expect(state.status).toBe('unknown')
    expect(s.workers[0].posted).toEqual([{ type: 'start', id: 1 }])
    s.workers[0].say({ type: 'started', id: 1 })
    expect(s.states).toEqual([{ status: 'available', message: '' }])
    vi.advanceTimersByTime(KEY_HOOK_START_LIMIT_MS * 2)
    expect(s.states).toHaveLength(1)
  })

  it('a start that never answers becomes unavailable and names the fallback chord', () => {
    const s = setup()
    s.load()
    vi.advanceTimersByTime(KEY_HOOK_START_LIMIT_MS)
    expect(s.states).toHaveLength(1)
    expect(s.states[0].status).toBe('unavailable')
    expect(s.states[0].message).toMatch(/Ctrl\+Shift\+C/)
  })

  it('a slow start still counts when it finally answers', () => {
    const s = setup()
    s.load()
    vi.advanceTimersByTime(KEY_HOOK_START_LIMIT_MS)
    s.workers[0].say({ type: 'started', id: 1 })
    expect(s.states.at(-1)?.status).toBe('available')
  })

  it('a failed start carries the reason', () => {
    const s = setup()
    s.load()
    s.workers[0].say({ type: 'failed', id: 1, why: 'could not start (Error)' })
    expect(s.states.at(-1)?.message).toContain('could not start (Error)')
    vi.advanceTimersByTime(KEY_HOOK_START_LIMIT_MS)
    expect(s.states).toHaveLength(1)
  })

  it('a worker that cannot be created is unavailable, never a throw', () => {
    const thread = createKeyHookThread(() => {
      throw new Error('no threads')
    })
    const { hook, state } = loadKeyHook(X11_X64, { thread, onState: vi.fn() })
    expect(hook).toBeNull()
    expect(state.status).toBe('unavailable')
  })

  it('a worker that dies reports unavailable, and the next start gets a new one', () => {
    const s = setup()
    s.load()
    s.workers[0].say({ type: 'started', id: 1 })
    s.workers[0].die()
    expect(s.states.at(-1)?.status).toBe('unavailable')
    s.load()
    s.workers[1].say({ type: 'started', id: 2 })
    expect(s.states.at(-1)?.status).toBe('available')
  })
}

function registerStopAndQuitTests(): void {
  it('passes the three key edges on, and nothing after stop()', () => {
    const s = setup()
    const { hook } = s.load()
    const [down, up, other] = [vi.fn(), vi.fn(), vi.fn()]
    hook!.onCtrlDown(down)
    hook!.onCtrlUp(up)
    hook!.onOtherKeyDown(other)
    const [worker] = s.workers
    worker.say({ type: 'started', id: 1 })
    worker.say({ type: 'ctrlDown', id: 1 })
    worker.say({ type: 'otherKeyDown', id: 1 })
    worker.say({ type: 'ctrlUp', id: 1 })
    expect([down, up, other].map((f) => f.mock.calls.length)).toEqual([1, 1, 1])
    hook!.stop()
    worker.say({ type: 'ctrlDown', id: 1 })
    expect(down).toHaveBeenCalledTimes(1)
    expect(worker.posted.at(-1)).toEqual({ type: 'stop', id: 1 })
  })

  it('a restart reuses the thread; the stopped hook reports no more state', () => {
    const s = setup()
    s.load().hook!.stop()
    s.load()
    expect(s.workers).toHaveLength(1)
    expect(s.workers[0].posted.map((m) => m.type)).toEqual(['start', 'stop', 'start'])
    s.workers[0].say({ type: 'started', id: 1 })
    expect(s.states).toEqual([])
    s.workers[0].say({ type: 'started', id: 2 })
    expect(s.states).toHaveLength(1)
  })

  it('idle(): true once every command is answered, false when the thread is stuck', async () => {
    const s = setup()
    await expect(s.thread.idle(1_000)).resolves.toBe(true) // never used
    const { hook } = s.load()
    hook!.stop()
    const answered = s.thread.idle(1_000)
    s.workers[0].say({ type: 'started', id: 1 })
    s.workers[0].say({ type: 'stopped', id: 1 })
    await expect(answered).resolves.toBe(true)

    expect(s.thread.busy()).toBe(false)

    s.load()
    expect(s.thread.busy()).toBe(true)
    const stuck = s.thread.idle(1_000)
    await vi.advanceTimersByTimeAsync(1_000)
    await expect(stuck).resolves.toBe(false)
  })
}

function registerPlatformTests(): void {
  const refused = (basics: PlatformBasics, trusted?: boolean): KeyHookLoad => {
    const createWorker = vi.fn()
    const load = loadKeyHook(basics, {
      thread: createKeyHookThread(createWorker),
      onState: vi.fn(),
      ...(trusted === undefined ? {} : { isTrustedAccessibilityClient: () => trusted })
    })
    expect(load.hook).toBeNull()
    expect(createWorker).not.toHaveBeenCalled()
    return load
  }

  it('Linux arm64 and Wayland answer from the static table without starting a thread', () => {
    expect(refused({ platform: 'linux', arch: 'arm64', session: 'x11' }).state.message).toMatch(
      /arm64/
    )
    refused({ platform: 'linux', arch: 'x64', session: 'wayland' })
  })

  it('macOS needs the Accessibility permission', () => {
    const denied = refused(MAC, false)
    expect(denied.state.status).toBe('needs-permission')
    expect(denied.state.settingsUrl).toMatch(/Privacy_Accessibility/)
    refused(MAC) // no probe wired → cannot verify → degrade, never assume
    const thread = createKeyHookThread(() => new FakeWorker())
    const granted = loadKeyHook(MAC, {
      thread,
      onState: vi.fn(),
      isTrustedAccessibilityClient: () => true
    })
    expect(granted.hook).not.toBeNull()
  })
}
