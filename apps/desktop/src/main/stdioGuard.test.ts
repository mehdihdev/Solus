// SOLUSDEV-326: main echoes companion stderr through console.warn. When the
// terminal or script that launched Electron goes away, stdout/stderr become a
// broken pipe and the write's async EPIPE was an uncaught main-process error.
import { EventEmitter } from 'node:events'
import { describe, expect, it } from 'vitest'
import { guardStdio } from './stdioGuard'

const pipeError = (code: string): NodeJS.ErrnoException =>
  Object.assign(new Error(`${code}: write`), { code })

describe('guardStdio', () => {
  it('swallows a closed-pipe error on each stream instead of letting it go uncaught', () => {
    const out = new EventEmitter()
    const err = new EventEmitter()
    guardStdio([out, err])
    for (const code of ['EPIPE', 'ERR_STREAM_DESTROYED', 'EOF']) {
      expect(() => out.emit('error', pipeError(code))).not.toThrow()
      expect(() => err.emit('error', pipeError(code))).not.toThrow()
    }
  })

  it('rethrows any other stream error so it is still reported', () => {
    const out = new EventEmitter()
    guardStdio([out])
    expect(() => out.emit('error', pipeError('EACCES'))).toThrow('EACCES')
  })

  it('guards a stream once, however often it is called', () => {
    const out = new EventEmitter()
    guardStdio([out])
    guardStdio([out])
    expect(out.listenerCount('error')).toBe(1)
  })
})
