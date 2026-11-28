// SOLUSDEV-330 P5b round 2, R4 rulings 2 and 6, in the camera stream hook. (2) The stream notes
// that its socket said `record on`, false again on a new stream or with no session, so the away
// watch knows a `record off` heard while the page was shown. (6) How the stream closes when its
// runner goes away is asked of `stopReason` at that moment: a fault release closes as a capture
// that ended (4000), anything else as a stop (1000).
import { act, renderHook } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import type { PartView } from '../benchScreen.types'
import type { CameraSource } from './cameraSource'
import type { MediaCloseReason, MediaSenderState } from './mediaSender'
import {
  useCameraStream,
  type CameraDeps,
  type CameraStreamState,
  type MediaSenderLike
} from './useCameraStream'

/** A camera that opens and delivers no frame until stopped. */
function crhSource(): CameraSource {
  let end = (): void => undefined
  const ended = new Promise<void>((resolve) => (end = resolve))
  return {
    stream: { id: 'crh-stream' } as unknown as MediaStream,
    track: new EventTarget() as unknown as MediaStreamTrack,
    settings: () => ({ width: 640, height: 360, fps: 15 }),
    frames: async function* () {
      yield* []
      await ended
    },
    stop: () => end()
  }
}

interface CrhSender extends MediaSenderLike {
  move: (change: Partial<MediaSenderState>) => void
  close: ReturnType<typeof vi.fn>
}

function crhSender(): CrhSender {
  let listener: (state: MediaSenderState) => void = () => undefined
  let state: MediaSenderState = {
    phase: 'connecting',
    streamId: null,
    deviceId: null,
    recording: false,
    closeCode: null,
    attempt: 0
  }
  return {
    get state() {
      return state
    },
    start: vi.fn(),
    onState: (next) => {
      listener = next
      return () => (listener = () => undefined)
    },
    sendPackets: vi.fn(),
    sendUnit: vi.fn(),
    close: vi.fn(),
    renew: vi.fn(),
    move: (change) => {
      state = { ...state, ...change }
      listener(state)
    }
  }
}

function crhRig(): { deps: CameraDeps; senders: CrhSender[] } {
  const senders: CrhSender[] = []
  const deps: CameraDeps = {
    openSource: async () => crhSource(),
    makeSender: () => {
      const sender = crhSender()
      senders.push(sender)
      return sender
    },
    encoder: {
      makeEncoder: () => {
        throw new Error('no encoder in this test')
      }
    },
    thumbnail: async () => new Uint8ClampedArray(64 * 36 * 4),
    luma: async () => null,
    now: () => 1
  }
  return { deps, senders }
}

const CRH_PART = { entity_id: 'cam', channels: [] } as unknown as PartView

interface CrhProps {
  sessionId: string | null
  deviceId: string
  stopReason?: () => MediaCloseReason
}

function crhMount(
  deps: CameraDeps,
  props: CrhProps
): ReturnType<typeof renderHook<CameraStreamState, CrhProps>> {
  return renderHook(
    (current: CrhProps) =>
      useCameraStream({
        projectId: 'p1',
        sessionId: current.sessionId,
        part: CRH_PART,
        deviceId: current.deviceId,
        deps,
        stopReason: current.stopReason
      }),
    { initialProps: props }
  )
}

const crhSettle = (): Promise<void> =>
  act(async () => {
    for (let tick = 0; tick < 6; tick += 1) await Promise.resolve()
  })

describe('useCameraStream heardRecordOn', () => {
  it('turns true at the first record on, stays through record off, and is false on a new stream', async () => {
    const { deps, senders } = crhRig()
    const { result, rerender } = crhMount(deps, { sessionId: 's1', deviceId: 'cam-1' })
    await crhSettle()
    const sender = senders[0]
    expect(result.current.heardRecordOn).toBe(false)

    act(() => sender.move({ phase: 'open', streamId: 'st-1', recording: false }))
    expect(result.current.heardRecordOn).toBe(false)
    act(() => sender.move({ recording: true }))
    expect(result.current.heardRecordOn).toBe(true)
    act(() => sender.move({ recording: false }))
    expect(result.current.heardRecordOn).toBe(true)

    // A reconnect is not a new stream until the server opens one.
    act(() => sender.move({ phase: 'reconnecting', streamId: null }))
    expect(result.current.heardRecordOn).toBe(true)
    act(() => sender.move({ phase: 'open', streamId: 'st-2', recording: false }))
    expect(result.current.heardRecordOn).toBe(false)
    act(() => sender.move({ recording: true }))
    expect(result.current.heardRecordOn).toBe(true)

    rerender({ sessionId: null, deviceId: 'cam-1' })
    expect(result.current.heardRecordOn).toBe(false)
  })

  it('a new stream opened already recording has heard record on', async () => {
    const { deps, senders } = crhRig()
    const { result } = crhMount(deps, { sessionId: 's1', deviceId: 'cam-1' })
    await crhSettle()
    act(() => senders[0].move({ phase: 'open', streamId: 'st-1', recording: true }))
    expect(result.current.heardRecordOn).toBe(true)
  })
})

describe('useCameraStream stopReason', () => {
  it('closes as a stop by default when the runner goes away', async () => {
    const { deps, senders } = crhRig()
    const { unmount } = crhMount(deps, { sessionId: 's1', deviceId: 'cam-1' })
    await crhSettle()
    unmount()
    expect(senders[0].close).toHaveBeenCalledWith('stopped')
  })

  it('asks stopReason when the runner goes away, not when it mounted', async () => {
    const { deps, senders } = crhRig()
    let reason: MediaCloseReason = 'stopped'
    const { unmount } = crhMount(deps, {
      sessionId: 's1',
      deviceId: 'cam-1',
      stopReason: () => reason
    })
    await crhSettle()
    reason = 'capture_ended'
    unmount()
    expect(senders[0].close).toHaveBeenCalledTimes(1)
    expect(senders[0].close).toHaveBeenCalledWith('capture_ended')
  })

  it('a session that goes away still closes as a stop', async () => {
    const { deps, senders } = crhRig()
    const { rerender } = crhMount(deps, {
      sessionId: 's1',
      deviceId: 'cam-1',
      stopReason: () => 'capture_ended'
    })
    await crhSettle()
    rerender({ sessionId: null, deviceId: 'cam-1', stopReason: () => 'capture_ended' })
    expect(senders[0].close).toHaveBeenCalledWith('stopped')
  })
})
