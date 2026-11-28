// SOLUSDEV-330 P5-09: the camera stream hook (1.13) over a fake camera, fake frames, a fake
// encoder and a fake media sender. Frames are fed one at a time and the hook's async tap is
// let settle between them; the wall clock is the test's own.
import { act } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import type { WirePacket } from './frameMeasures'
import {
  FRAME_US,
  UcsEncoder,
  UcsSource,
  WALL_START_MS,
  frame,
  mount,
  resetWall,
  rig,
  settleUcs as settle,
  wallMs,
  type UcsFrame,
  type UcsRig
} from './useCameraStream.testRig'

/** Pushes one frame per step: frame time advances by `frameStepUs`, the wall by `wallStepMs`. */
async function feed(
  test: UcsRig,
  source: UcsSource,
  count: number,
  options: { start?: number; frameStepUs?: number; wallStepMs?: number; level?: number } = {}
): Promise<UcsFrame[]> {
  const { start = 0, frameStepUs = FRAME_US, wallStepMs = FRAME_US / 1000, level = 100 } = options
  const fed: UcsFrame[] = []
  for (let index = 0; index < count; index += 1) {
    if (index > 0) test.advance(wallStepMs)
    const next = frame(start + index * frameStepUs, level)
    fed.push(next)
    source.push(next)
    await settle()
  }
  return fed
}

beforeEach(() => {
  resetWall()
})

describe('useCameraStream', () => {
  it('no pick reads no_pick and opens nothing', async () => {
    const test = rig()
    const { result } = mount(test, { sessionId: 's1', deviceId: null })
    await settle()
    expect(result.current.phase).toBe('no_pick')
    expect(result.current.stream).toBeNull()
    expect(result.current.link).toBeNull()
    expect(test.deps.openSource).not.toHaveBeenCalled()
    expect(test.deps.makeSender).not.toHaveBeenCalled()
  })

  it('a pick with no session plays and sends nothing', async () => {
    const test = rig()
    const { result } = mount(test, { sessionId: null, deviceId: 'cam-1' })
    expect(result.current.phase).toBe('opening')
    await settle()
    expect(test.deps.openSource).toHaveBeenCalledWith('cam-1')
    expect(result.current.phase).toBe('live')
    expect(result.current.stream).toBe(test.sources[0].stream)
    expect(result.current.link).toBeNull()
    const fed = await feed(test, test.sources[0], 4)
    expect(test.deps.makeSender).not.toHaveBeenCalled()
    expect(fed.every((each) => each.close.mock.calls.length === 1)).toBe(true)
    expect(result.current.fps).not.toBeNull()
  })

  it('a camera that cannot open reads failed', async () => {
    const test = rig()
    test.deps.openSource = vi.fn(async () => {
      throw new Error('busy')
    })
    const { result } = mount(test, { sessionId: 's1', deviceId: 'cam-1' })
    await settle()
    expect(result.current.phase).toBe('failed')
    expect(test.deps.makeSender).not.toHaveBeenCalled()
  })

  it('a pick opens the camera and the sender, one packet per tap at 5 Hz, every frame closed', async () => {
    const test = rig()
    const { result } = mount(test, { sessionId: 's1', deviceId: 'cam-1' })
    await settle()
    const sender = test.senders[0]
    expect(test.deps.makeSender).toHaveBeenCalledWith('s1', 'p1')
    expect(sender.started).toEqual([{ partId: 'cam', width: 640, height: 360, fps: 15 }])
    expect(result.current.link).toBe('connecting')
    await act(async () => sender.opened('stream-1'))
    expect(result.current.link).toBe('open')
    const fed = await feed(test, test.sources[0], 15)
    expect(sender.packets).toHaveLength(5)
    expect(sender.packets.every((packet) => packet.device_id === 'usb:BENCH-CAM')).toBe(true)
    // The first second carries no frame rate (entry 35): the second tap has the other three.
    expect(Object.keys(sender.packets[1].values).sort()).toEqual([
      'cam.brightness',
      'frame_signature',
      'scene_change'
    ])
    expect(sender.packets[0].units['cam.brightness']).toBe('%')
    expect(sender.packets.map((packet) => packet.seq)).toEqual([0, 1, 2, 3, 4])
    expect(fed.every((each) => each.close.mock.calls.length === 1)).toBe(true)
    expect(sender.units).toEqual([])
  })
})

describe('useCameraStream: packets and units', () => {
  it('sends no packet before the sender is open', async () => {
    const test = rig()
    mount(test, { sessionId: 's1', deviceId: 'cam-1' })
    await settle()
    await feed(test, test.sources[0], 6)
    expect(test.senders[0].packets).toEqual([])
  })

  it('units go out only while recording', async () => {
    const test = rig()
    const { result } = mount(test, { sessionId: 's1', deviceId: 'cam-1' })
    await settle()
    const sender = test.senders[0]
    await act(async () => sender.opened('stream-1'))
    await feed(test, test.sources[0], 3)
    expect(sender.units).toEqual([])
    expect(test.encoders).toHaveLength(0)
    await act(async () => sender.set({ recording: true }))
    expect(result.current.recording).toBe(true)
    await feed(test, test.sources[0], 3, { start: 3 * FRAME_US })
    expect(sender.units).toHaveLength(3)
    expect(sender.units[0].key).toBe(true)
    expect(sender.units[1].key).toBe(false)
    await act(async () => sender.set({ recording: false }))
    await feed(test, test.sources[0], 3, { start: 6 * FRAME_US })
    expect(sender.units).toHaveLength(3)
    expect(test.encoders[0].state).toBe('closed')
  })

  it('a recording turned on again starts a new encoder, with a key unit first', async () => {
    const test = rig()
    mount(test, { sessionId: 's1', deviceId: 'cam-1' })
    await settle()
    const sender = test.senders[0]
    await act(async () => sender.opened('stream-1', true))
    await feed(test, test.sources[0], 2)
    await act(async () => sender.set({ recording: false }))
    await act(async () => sender.set({ recording: true }))
    await feed(test, test.sources[0], 2, { start: 2 * FRAME_US })
    expect(test.encoders).toHaveLength(2)
    expect(sender.units.map((unit) => unit.key)).toEqual([true, false, true, false])
  })
})

describe('useCameraStream: capture times', () => {
  it('the wall anchor maps frame times', async () => {
    const test = rig()
    mount(test, { sessionId: 's1', deviceId: 'cam-1' })
    await settle()
    const sender = test.senders[0]
    await act(async () => sender.opened('stream-1', true))
    await feed(test, test.sources[0], 4, { start: 5_000 })
    const start = WALL_START_MS * 1000
    expect(sender.units.map((unit) => unit.captureUs)).toEqual([
      start,
      start + FRAME_US,
      start + 2 * FRAME_US,
      start + 3 * FRAME_US
    ])
    expect(sender.packets[0].ts_us).toBe(start)
  })

  it('a frame clock running fast re-anchors and the capture times never go back', async () => {
    const test = rig()
    mount(test, { sessionId: 's1', deviceId: 'cam-1' })
    await settle()
    const sender = test.senders[0]
    await act(async () => sender.opened('stream-1', true))
    // The frame clock runs 2 s ahead of the wall over 40 frames: it drifts past 1 s and re-anchors.
    await feed(test, test.sources[0], 41, { frameStepUs: 100_000, wallStepMs: 50 })
    const times = sender.units.map((unit) => unit.captureUs)
    const steps = times.slice(1).map((at, index) => at - times[index])
    expect(steps.every((step) => step >= 1)).toBe(true)
    expect(steps).toContain(1)
    const packetTimes = sender.packets.map((packet) => packet.ts_us)
    expect(packetTimes.slice(1).every((at, index) => at > packetTimes[index])).toBe(true)
    const last = times[times.length - 1]
    expect(last - wallMs * 1000).toBeLessThanOrEqual(1_000_000)
  })

  it("a reconnect's new stream starts its own last sent time", async () => {
    const test = rig()
    mount(test, { sessionId: 's1', deviceId: 'cam-1' })
    await settle()
    const sender = test.senders[0]
    await act(async () => sender.opened('stream-1', true))
    await feed(test, test.sources[0], 23, { frameStepUs: 100_000, wallStepMs: 50 })
    const before = sender.units[sender.units.length - 1].captureUs
    expect(before).toBeGreaterThan(wallMs * 1000)
    await act(async () => sender.set({ phase: 'reconnecting', streamId: null, recording: false }))
    await act(async () => sender.opened('stream-2', true))
    test.advance(50)
    await feed(test, test.sources[0], 1, { start: 23 * 100_000 })
    const after = sender.units[sender.units.length - 1]
    expect(after.key).toBe(true)
    expect(after.captureUs).toBeLessThan(before)
    expect(test.encoders).toHaveLength(2)
  })
})

// Entry 18: the socket refuses a time more than 5 s ahead of its clock, for good (4400).
describe('useCameraStream: a wall clock stepped back', () => {
  it('a wall clock stepped back 10 s asks for a new stream, never sending ahead of the clock', async () => {
    const test = rig()
    mount(test, { sessionId: 's1', deviceId: 'cam-1' })
    await settle()
    const sender = test.senders[0]
    await act(async () => sender.opened('stream-1', true))
    await feed(test, test.sources[0], 5)
    const sent = { units: sender.units.length, packets: sender.packets.length }
    test.advance(-10_000)
    await feed(test, test.sources[0], 4, { start: 5 * FRAME_US })
    expect(sender.renew).toHaveBeenCalledTimes(1)
    expect(sender.units).toHaveLength(sent.units)
    expect(sender.packets).toHaveLength(sent.packets)
    await act(async () => sender.opened('stream-2', true))
    await feed(test, test.sources[0], 4, { start: 9 * FRAME_US })
    const after = sender.units.slice(sent.units)
    expect(after[0].key).toBe(true)
    const packets = sender.packets.slice(sent.packets)
    const late = [...after.map((unit) => unit.captureUs), ...packets.map((p) => p.ts_us)]
    expect(late.every((at) => at - wallMs * 1000 <= 1_000_000)).toBe(true)
    expect(after[0].captureUs).toBeLessThan(WALL_START_MS * 1000)
    expect(test.encoders).toHaveLength(2)
  })

  it('a wall clock stepped back 3 s keeps the stream, its times rising and within 5 s', async () => {
    const test = rig()
    mount(test, { sessionId: 's1', deviceId: 'cam-1' })
    await settle()
    const sender = test.senders[0]
    await act(async () => sender.opened('stream-1', true))
    await feed(test, test.sources[0], 5)
    test.advance(-3_000)
    await feed(test, test.sources[0], 6, { start: 5 * FRAME_US })
    expect(sender.renew).not.toHaveBeenCalled()
    const times = sender.units.map((unit) => unit.captureUs)
    expect(times.slice(1).every((at, index) => at > times[index])).toBe(true)
    expect(times.every((at) => at - wallMs * 1000 <= 5_000_000)).toBe(true)
  })
})

describe('useCameraStream: the frame rate of the first second (entry 35)', () => {
  const rates = (packets: readonly WirePacket[]): (number | undefined)[] =>
    packets.map((packet) => packet.values['cam.frame_rate'])

  it('carries no frame rate until the capture has run one second, then about 15', async () => {
    const test = rig()
    mount(test, { sessionId: 's1', deviceId: 'cam-1' })
    await settle()
    const sender = test.senders[0]
    await act(async () => sender.opened('stream-1'))
    await feed(test, test.sources[0], 16)
    expect(rates(sender.packets)).toEqual([
      undefined,
      undefined,
      undefined,
      undefined,
      undefined,
      15
    ])
  })

  it('carries none in the first second of a new stream either', async () => {
    const test = rig()
    mount(test, { sessionId: 's1', deviceId: 'cam-1' })
    await settle()
    const sender = test.senders[0]
    await act(async () => sender.opened('stream-1'))
    await feed(test, test.sources[0], 16)
    await act(async () => sender.set({ phase: 'reconnecting', streamId: null }))
    await act(async () => sender.opened('stream-2'))
    const before = sender.packets.length
    await feed(test, test.sources[0], 18, { start: 16 * FRAME_US })
    const fresh = rates(sender.packets.slice(before))
    expect(fresh.slice(0, 5)).toEqual([undefined, undefined, undefined, undefined, undefined])
    expect(fresh.at(-1)).toBe(15)
  })
})

describe('useCameraStream: link and failures', () => {
  it('link follows the sender: reconnecting, then failed', async () => {
    const test = rig()
    const { result } = mount(test, { sessionId: 's1', deviceId: 'cam-1' })
    await settle()
    const sender = test.senders[0]
    await act(async () => sender.opened('stream-1'))
    await act(async () => sender.set({ phase: 'reconnecting', streamId: null }))
    expect(result.current.link).toBe('reconnecting')
    await act(async () => sender.set({ phase: 'failed' }))
    expect(result.current.link).toBe('failed')
    expect(result.current.phase).toBe('live')
  })

  // Ruling D4.3 and D4.4: a camera that stopped is not one that could not open, and its socket
  // says the capture ended (4000), not a deliberate stop (1000).
  it('a track that ends after its frames reads ended and closes the sender as a capture that ended', async () => {
    const test = rig()
    const { result } = mount(test, { sessionId: 's1', deviceId: 'cam-1' })
    await settle()
    await act(async () => test.senders[0].opened('stream-1'))
    await feed(test, test.sources[0], 2)
    await act(async () => test.sources[0].fakeTrack.dispatchEvent(new Event('ended')))
    expect(result.current.phase).toBe('ended')
    expect(result.current.stream).toBeNull()
    expect(test.senders[0].close).toHaveBeenCalledTimes(1)
    expect(test.senders[0].close).toHaveBeenCalledWith('capture_ended')
    expect(test.sources[0].stop).toHaveBeenCalled()
  })

  it('a track that ends before any frame reads failed, its socket closed as a capture that ended', async () => {
    const test = rig()
    const { result } = mount(test, { sessionId: 's1', deviceId: 'cam-1' })
    await settle()
    await act(async () => test.senders[0].opened('stream-1'))
    await act(async () => test.sources[0].fakeTrack.dispatchEvent(new Event('ended')))
    expect(result.current.phase).toBe('failed')
    expect(test.senders[0].close).toHaveBeenCalledWith('capture_ended')
  })

  it('an encoder that fails reads encoderFailed and the measures go on', async () => {
    const test = rig()
    const { result } = mount(test, { sessionId: 's1', deviceId: 'cam-1' })
    await settle()
    const sender = test.senders[0]
    await act(async () => sender.opened('stream-1', true))
    await feed(test, test.sources[0], 1)
    await act(async () => test.encoders[0].fail())
    expect(result.current.encoderFailed).toBe(true)
    const packets = sender.packets.length
    await feed(test, test.sources[0], 6, { start: FRAME_US })
    expect(test.encoders).toHaveLength(1)
    expect(sender.units).toHaveLength(1)
    expect(sender.packets.length).toBeGreaterThan(packets)
  })
})

// Entry 19: a retired encoder still flushing when the recording comes back on.
describe('useCameraStream: retired and unmade encoders', () => {
  it("a retired encoder's failure leaves the current encoder recording", async () => {
    const test = rig()
    const flushes: (() => void)[] = []
    test.deps.encoder = {
      makeEncoder: (init) => {
        const encoder = new UcsEncoder(init)
        encoder.flush = () => new Promise<void>((resolve) => flushes.push(resolve))
        test.encoders.push(encoder)
        return encoder
      }
    }
    const { result } = mount(test, { sessionId: 's1', deviceId: 'cam-1' })
    await settle()
    const sender = test.senders[0]
    await act(async () => sender.opened('stream-1', true))
    await feed(test, test.sources[0], 1)
    await act(async () => sender.set({ recording: false }))
    await act(async () => sender.set({ recording: true }))
    await feed(test, test.sources[0], 1, { start: FRAME_US })
    const [retired, current] = test.encoders
    await act(async () => retired.fail())
    expect(result.current.encoderFailed).toBe(false)
    await feed(test, test.sources[0], 2, { start: 2 * FRAME_US })
    expect(sender.units).toHaveLength(4)
    expect(current.state).toBe('configured')
    expect(test.encoders).toHaveLength(2)
    await act(async () => flushes.forEach((resolve) => resolve()))
  })

  it('an encoder that cannot be made reads encoderFailed', async () => {
    const test = rig()
    test.deps.encoder = {
      makeEncoder: () => {
        throw new Error('no codec')
      }
    }
    const { result } = mount(test, { sessionId: 's1', deviceId: 'cam-1' })
    await settle()
    await act(async () => test.senders[0].opened('stream-1', true))
    await feed(test, test.sources[0], 3)
    expect(result.current.encoderFailed).toBe(true)
    expect(test.senders[0].units).toEqual([])
    expect(test.senders[0].packets.length).toBeGreaterThan(0)
  })
})

describe('useCameraStream: stopping', () => {
  it('unmount stops the track and closes the sender', async () => {
    const test = rig()
    const { unmount } = mount(test, { sessionId: 's1', deviceId: 'cam-1' })
    await settle()
    unmount()
    expect(test.sources[0].stop).toHaveBeenCalled()
    expect(test.senders[0].close).toHaveBeenCalledTimes(1)
    expect(test.senders[0].close).toHaveBeenCalledWith('stopped')
  })

  it('a camera opened after unmount is stopped at once', async () => {
    const test = rig()
    const { unmount } = mount(test, { sessionId: 's1', deviceId: 'cam-1' })
    unmount()
    await settle()
    expect(test.sources[0].stop).toHaveBeenCalled()
    expect(test.deps.makeSender).not.toHaveBeenCalled()
  })

  it('a device change stops the old camera and opens the new one', async () => {
    const test = rig()
    const { rerender, result } = mount(test, { sessionId: 's1', deviceId: 'cam-1' })
    await settle()
    rerender({ sessionId: 's1', deviceId: 'cam-2' })
    expect(result.current.phase).toBe('opening')
    await settle()
    expect(test.sources[0].stop).toHaveBeenCalled()
    expect(test.senders[0].close).toHaveBeenCalledWith('stopped')
    expect(test.deps.openSource).toHaveBeenLastCalledWith('cam-2')
    expect(result.current.phase).toBe('live')
  })

  it('a part change stops everything and starts again', async () => {
    const test = rig()
    const { rerender } = mount(test, { sessionId: 's1', deviceId: 'cam-1', partId: 'cam' })
    await settle()
    rerender({ sessionId: 's1', deviceId: 'cam-1', partId: 'cam-b' })
    await settle()
    expect(test.sources[0].stop).toHaveBeenCalled()
    expect(test.senders[1].started[0].partId).toBe('cam-b')
  })

  // Ruling D1.2 (entry 20): the session is not part of what opens the camera.
  it('a session end closes the sender; the camera plays on unsent, never reopened', async () => {
    const test = rig()
    const { rerender, result } = mount(test, { sessionId: 's1', deviceId: 'cam-1' })
    await settle()
    await act(async () => test.senders[0].opened('stream-1'))
    rerender({ sessionId: null, deviceId: 'cam-1' })
    await settle()
    expect(test.sources[0].stop).not.toHaveBeenCalled()
    expect(test.deps.openSource).toHaveBeenCalledTimes(1)
    expect(test.senders[0].close).toHaveBeenCalledTimes(1)
    expect(test.senders[0].close).toHaveBeenCalledWith('stopped')
    expect(test.senders).toHaveLength(1)
    expect(result.current.phase).toBe('live')
    expect(result.current.link).toBeNull()
    await feed(test, test.sources[0], 4)
    expect(test.senders[0].packets).toEqual([])
  })
})

describe('useCameraStream: the session comes and goes', () => {
  it('a session arriving after the camera opened does not reopen the camera', async () => {
    const test = rig()
    const { rerender, result } = mount(test, { sessionId: null, deviceId: 'cam-1' })
    await settle()
    rerender({ sessionId: 's1', deviceId: 'cam-1' })
    expect(result.current.phase).toBe('live')
    await settle()
    expect(test.deps.openSource).toHaveBeenCalledTimes(1)
    expect(test.sources[0].stop).not.toHaveBeenCalled()
    expect(test.deps.makeSender).toHaveBeenCalledTimes(1)
    expect(test.deps.makeSender).toHaveBeenCalledWith('s1', 'p1')
    expect(test.senders[0].started[0].partId).toBe('cam')
    expect(result.current.phase).toBe('live')
    expect(result.current.link).toBe('connecting')
  })

  it('a session that arrives while the camera opens is attached once it is open', async () => {
    const test = rig()
    const { rerender } = mount(test, { sessionId: null, deviceId: 'cam-1' })
    rerender({ sessionId: 's1', deviceId: 'cam-1' })
    await settle()
    expect(test.deps.openSource).toHaveBeenCalledTimes(1)
    expect(test.deps.makeSender).toHaveBeenCalledTimes(1)
    expect(test.senders[0].started).toHaveLength(1)
  })

  it('another session swaps the sender, not the camera', async () => {
    const test = rig()
    const { rerender } = mount(test, { sessionId: 's1', deviceId: 'cam-1' })
    await settle()
    rerender({ sessionId: 's2', deviceId: 'cam-1' })
    await settle()
    expect(test.senders[0].close).toHaveBeenCalledTimes(1)
    expect(test.senders.map((sender) => sender.sessionId)).toEqual(['s1', 's2'])
    expect(test.sources[0].stop).not.toHaveBeenCalled()
    expect(test.deps.openSource).toHaveBeenCalledTimes(1)
  })
})

describe('useCameraStream: the end of the frames (entry 36)', () => {
  it('a frame loop that finishes after its frames reads ended and closes the sender once', async () => {
    const test = rig()
    const { result } = mount(test, { sessionId: 's1', deviceId: 'cam-1' })
    await settle()
    await act(async () => test.senders[0].opened('stream-1'))
    await feed(test, test.sources[0], 2)
    // A programmatic track.stop(): no `ended` event, the reader is done.
    await act(async () => test.sources[0].end())
    await settle()
    expect(result.current.phase).toBe('ended')
    expect(result.current.stream).toBeNull()
    expect(test.senders[0].close).toHaveBeenCalledTimes(1)
    expect(test.senders[0].close).toHaveBeenCalledWith('capture_ended')
  })

  it('a frame loop that throws before any frame reads failed, closed as a capture that ended', async () => {
    const test = rig()
    test.deps.openSource = vi.fn(async () => {
      const source = new UcsSource()
      test.sources.push(source)
      source.frames = async function* () {
        yield* []
        throw new Error('reader failed')
      }
      return source
    })
    const { result } = mount(test, { sessionId: 's1', deviceId: 'cam-1' })
    await settle()
    expect(result.current.phase).toBe('failed')
    expect(test.senders[0].close).toHaveBeenCalledTimes(1)
    expect(test.senders[0].close).toHaveBeenCalledWith('capture_ended')
  })
})

describe('useCameraStream: what the window reads', () => {
  it('behindMs and fps move', async () => {
    const test = rig()
    const { result } = mount(test, { sessionId: 's1', deviceId: 'cam-1' })
    await settle()
    await act(async () => test.senders[0].opened('stream-1'))
    await feed(test, test.sources[0], 1)
    expect(result.current.fps).toBe(1)
    expect(result.current.behindMs).toBe(0)
    expect(result.current.lastFrameAt).toBe(wallMs)
    // The wall runs 30 ms a frame slower than the camera: the frames fall behind. The last
    // frame fed is a tap's (the state moves at the tap's 5 Hz, not at every frame).
    test.advance(FRAME_US / 1000 + 30)
    await feed(test, test.sources[0], 12, { start: FRAME_US, wallStepMs: FRAME_US / 1000 + 30 })
    expect(result.current.fps).toBe(13)
    expect(result.current.behindMs).toBeGreaterThan(300)
    expect(result.current.lastFrameAt).toBe(wallMs)
    expect([result.current.width, result.current.height]).toEqual([640, 360])
  })
})
