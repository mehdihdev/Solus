import { describe, expect, it, vi } from 'vitest'
import { serveKeyHook, type FromKeyHookWorker, type ToKeyHookWorker } from './keyHookWorker'

const CTRL = 29
const CTRL_RIGHT = 3613

type Listener = (e: { keycode: number }) => void

/** Like the real module: ONE shared EventEmitter that keeps every listener. */
function fakeUiohook(start: () => void = () => {}): {
  mod: unknown
  stop: ReturnType<typeof vi.fn>
  emit(event: 'keydown' | 'keyup', keycode: number): void
} {
  const listeners = new Map<string, Listener[]>()
  const stop = vi.fn()
  const uIOhook = {
    on: (event: string, cb: Listener) =>
      void listeners.set(event, [...(listeners.get(event) ?? []), cb]),
    removeListener: (event: string, cb: Listener) =>
      void listeners.set(
        event,
        (listeners.get(event) ?? []).filter((l) => l !== cb)
      ),
    start,
    stop
  }
  return {
    mod: { uIOhook, UiohookKey: { Ctrl: CTRL, CtrlRight: CTRL_RIGHT } },
    stop,
    emit: (event: 'keydown' | 'keyup', keycode: number) => {
      for (const l of listeners.get(event) ?? []) l({ keycode })
    }
  }
}

function serve(load: () => unknown): {
  sent: FromKeyHookWorker[]
  send(m: ToKeyHookWorker): void
} {
  const sent: FromKeyHookWorker[] = []
  let receive: (m: ToKeyHookWorker) => void = () => {}
  serveKeyHook(
    { postMessage: (m) => void sent.push(m), on: (_event, cb) => void (receive = cb) },
    load
  )
  return { sent, send: (m: ToKeyHookWorker) => receive(m) }
}

describe('serveKeyHook (the worker side of the key hook, SOLUSDEV-342)', () => {
  it('reports ctrl edges and chords once each, and never a key code', () => {
    const fake = fakeUiohook()
    const w = serve(() => fake.mod)
    w.send({ type: 'start', id: 1 })
    fake.emit('keydown', 46) // a bare C: not a chord, never reported
    fake.emit('keydown', CTRL)
    fake.emit('keydown', CTRL) // autorepeat
    fake.emit('keydown', 46) // Ctrl+C
    fake.emit('keyup', CTRL)
    fake.emit('keyup', CTRL)
    fake.emit('keydown', CTRL_RIGHT)
    fake.emit('keyup', CTRL_RIGHT)
    expect(w.sent).toEqual([
      { type: 'started', id: 1 },
      { type: 'ctrlDown', id: 1 },
      { type: 'otherKeyDown', id: 1 },
      { type: 'ctrlUp', id: 1 },
      { type: 'ctrlDown', id: 1 },
      { type: 'ctrlUp', id: 1 }
    ])
  })

  // SOLUSDEV-326: listeners a stopped hook left behind fired the old summon too.
  it('a restart reports each key once, under the new id', () => {
    const fake = fakeUiohook()
    const w = serve(() => fake.mod)
    w.send({ type: 'start', id: 1 })
    w.send({ type: 'stop', id: 1 })
    w.send({ type: 'start', id: 2 })
    fake.emit('keydown', CTRL)
    expect(fake.stop).toHaveBeenCalledTimes(1)
    expect(w.sent).toEqual([
      { type: 'started', id: 1 },
      { type: 'stopped', id: 1 },
      { type: 'started', id: 2 },
      { type: 'ctrlDown', id: 2 }
    ])
  })

  it('a module that will not load fails with its code, never its path', () => {
    const w = serve(() => {
      throw Object.assign(new Error('/home/x/node_modules/a.node: bad'), {
        code: 'ERR_DLOPEN_FAILED'
      })
    })
    w.send({ type: 'start', id: 1 })
    expect(w.sent).toEqual([
      { type: 'failed', id: 1, why: 'could not be loaded (ERR_DLOPEN_FAILED)' }
    ])
  })

  it('a start() that throws and a module of the wrong shape both fail', () => {
    const throwing = serve(
      () =>
        fakeUiohook(() => {
          throw new Error('X11 record extension missing')
        }).mod
    )
    throwing.send({ type: 'start', id: 1 })
    expect(throwing.sent).toEqual([{ type: 'failed', id: 1, why: 'could not start (Error)' }])
    const shapeless = serve(() => ({}))
    shapeless.send({ type: 'start', id: 1 })
    expect(shapeless.sent).toEqual([{ type: 'failed', id: 1, why: 'has an unexpected shape' }])
  })

  it('stop after a failed start, and a stop() that throws, still answer', () => {
    const w = serve(() => ({}))
    w.send({ type: 'start', id: 1 })
    w.send({ type: 'stop', id: 1 })
    expect(w.sent.at(-1)).toEqual({ type: 'stopped', id: 1 })
    const fake = fakeUiohook()
    fake.stop.mockImplementation(() => {
      throw new Error('gone')
    })
    const v = serve(() => fake.mod)
    v.send({ type: 'start', id: 1 })
    v.send({ type: 'stop', id: 1 })
    expect(v.sent.at(-1)).toEqual({ type: 'stopped', id: 1 })
  })
})
