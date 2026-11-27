// SOLUSDEV-326: once the terminal or script that launched Electron goes away,
// stdout/stderr are a broken pipe. Node's console swallows the synchronous
// failure but the stream then emits EPIPE asynchronously, which nobody listens
// for — so a console.warn (e.g. echoing the SOL companion's stderr) became an
// uncaught main-process error. Losing console output then is expected; any
// other stream error still surfaces.
import type { EventEmitter } from 'node:events'

const CLOSED_PIPE = new Set(['EPIPE', 'ERR_STREAM_DESTROYED', 'EOF'])
const guarded = new WeakSet<EventEmitter>()

export function guardStdio(streams: readonly EventEmitter[]): void {
  for (const stream of streams) {
    if (guarded.has(stream)) continue
    guarded.add(stream)
    stream.on('error', (error: NodeJS.ErrnoException) => {
      if (error.code && CLOSED_PIPE.has(error.code)) return
      throw error
    })
  }
}
