// SOLUSDEV-330 P5-16 RV2: a camera row's frame strip (spec 1.15). One canvas of slots every 48 px
// across the track, at most 32; each slot reads the key unit at or before its time from the frames
// route (`from_ms` alone, at most 4 reads in flight, each artifact and time read once), decodes it
// and draws it scaled into its slot. The slot nearest a finding's first occurrence carries the
// `--err` border class and the finding's F tag. A failed read leaves its slot empty.
import { act, render, type RenderResult } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { FindingFocusContext, createFindingFocusStore } from '../findings/benchFindingFocusStore'
import type { VideoFrameLike } from '../media/cameraSource'
import type { VideoDecoderInitLike, VideoDecoderLike } from '../media/recordedVideo'
import type { SensorReference } from '../runs/runsApi'
import { RecordedFrameStrip, type RecordedFrameStripProps } from './RecordedFrameStrip'

const STARTED = '2026-11-19T14:05:00.000Z'
const T0 = Date.parse(STARTED)
const SPAN = 100_000

function segmentRow(artifactId: string, fromMs: number, toMs: number): SensorReference {
  return {
    artifact_id: artifactId,
    timestamp: new Date(T0 + fromMs).toISOString(),
    kind: 'camera',
    device_id: 'usb:CAM',
    segment: {
      from_at: new Date(T0 + fromMs).toISOString(),
      to_at: new Date(T0 + toMs).toISOString(),
      codec: 'avc1.42E01F',
      producer: 'solus-desktop',
      width: 640,
      height: 360,
      frame_count: 900
    }
  }
}

/** A frames body (1.5) holding one key unit. */
function keyBody(captureUs: number): ArrayBuffer {
  const data = [0, 0, 1, 0x65, 1]
  const out = new Uint8Array(8 + 13 + data.length)
  const view = new DataView(out.buffer)
  out.set([0x53, 0x56, 0x55, 0x31, 0, 0, 0, 0])
  view.setUint32(8, 9 + data.length)
  out[12] = 1
  view.setBigInt64(13, BigInt(captureUs))
  out.set(data, 21)
  return out.buffer
}

const frame = (timestamp: number): VideoFrameLike => ({
  timestamp,
  format: 'I420',
  codedWidth: 640,
  codedHeight: 360,
  visibleRect: null,
  allocationSize: () => 0,
  copyTo: async () => [],
  close: vi.fn()
})

function fakeDecoder(init: VideoDecoderInitLike): VideoDecoderLike {
  return {
    state: 'configured',
    configure: vi.fn(),
    decode: (chunk) => init.output(frame(chunk.timestamp)),
    flush: async () => undefined,
    reset: vi.fn(),
    close: vi.fn()
  }
}

let drawImage: ReturnType<typeof vi.fn>

beforeEach(() => {
  drawImage = vi.fn()
  vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockImplementation(function () {
    return { drawImage, clearRect: vi.fn() }
  } as unknown as HTMLCanvasElement['getContext'])
})

afterEach(() => {
  vi.restoreAllMocks()
})

function widthOf(px: number): void {
  vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockReturnValue({
    width: px,
    height: 26
  } as DOMRect)
}

type Fetch = NonNullable<NonNullable<RecordedFrameStripProps['deps']>['fetchFrames']>

interface RfsView extends RenderResult {
  fetch: ReturnType<typeof vi.fn>
}

function renderStrip(
  overrides: Partial<RecordedFrameStripProps> = {},
  fetchFrames?: Fetch
): RfsView {
  const fetch: Fetch =
    fetchFrames ??
    vi.fn(async (_p, _r, _a, ask: { fromMs: number }) => keyBody((T0 + ask.fromMs) * 1000))
  const store = createFindingFocusStore()
  store.getState().setFindings([{ id: 'f1', at: 0 }])
  const props: RecordedFrameStripProps = {
    projectId: 'p1',
    runId: 'run-1',
    startedAt: STARTED,
    spanMs: SPAN,
    sensors: [segmentRow('v1', 0, SPAN)],
    tags: [],
    onJump: vi.fn(),
    ...overrides,
    deps: { fetchFrames: fetch, decoder: { makeDecoder: fakeDecoder }, ...overrides.deps }
  }
  const view = render(
    <FindingFocusContext.Provider value={store}>
      <RecordedFrameStrip {...props} />
    </FindingFocusContext.Provider>
  )
  return { ...view, fetch: fetch as ReturnType<typeof vi.fn> }
}

const flush = (): Promise<void> => act(async () => {})
const slotsOf = (root: HTMLElement): string | null | undefined =>
  root.querySelector('canvas')?.getAttribute('data-slots')

describe('RecordedFrameStrip: the slots', () => {
  it('lays out one canvas with a slot every 48 px', async () => {
    widthOf(480)
    const { container, fetch } = renderStrip()
    await flush()

    expect(container.querySelectorAll('canvas')).toHaveLength(1)
    expect(slotsOf(container)).toBe('10')
    expect(fetch).toHaveBeenCalledTimes(10)
    expect(fetch.mock.calls[0]).toEqual(['p1', 'run-1', 'v1', { fromMs: 5000 }, expect.anything()])
    expect(drawImage).toHaveBeenCalledTimes(10)
    expect(drawImage.mock.calls[1].slice(1)).toEqual([48 + 1, 1, 46, 24])
  })

  it('takes at most 32 slots on a wide track', async () => {
    widthOf(4800)
    const { container } = renderStrip()
    await flush()
    expect(slotsOf(container)).toBe('32')
  })

  it('reads no slot that no segment covers', async () => {
    widthOf(480)
    const { fetch } = renderStrip({ sensors: [segmentRow('v1', 0, SPAN / 2)] })
    await flush()
    expect(fetch).toHaveBeenCalledTimes(5)
  })
})

// Entry 39: a slot whose time is before its segment's first unit, the segment starting inside
// the slot's span, asks at the segment's start, rounded up to a whole millisecond.
describe("RecordedFrameStrip: a slot before its segment's start", () => {
  /** A segment row whose `from_at` carries microseconds, as the server writes it. */
  function rowFromUs(artifactId: string, fromUs: number, toMs: number): SensorReference {
    const base = segmentRow(artifactId, Math.floor(fromUs / 1000), toMs)
    const whole = new Date(T0 + Math.floor(fromUs / 1000)).toISOString().slice(0, -1)
    const fromAt = `${whole}${String(fromUs % 1000).padStart(3, '0')}Z`
    return { ...base, segment: base.segment && { ...base.segment, from_at: fromAt } }
  }

  it("asks the first slot at the segment's start, not at its own time", async () => {
    widthOf(480)
    const { fetch } = renderStrip({ sensors: [rowFromUs('v1', 5_300_400, SPAN)] })
    await flush()
    expect(fetch.mock.calls[0].slice(2, 4)).toEqual(['v1', { fromMs: 5301 }])
    expect(fetch).toHaveBeenCalledTimes(10)
    expect(drawImage).toHaveBeenCalledTimes(10)
  })

  it("leaves a slot wholly before a later segment's start empty", async () => {
    widthOf(480)
    const { fetch } = renderStrip({
      sensors: [segmentRow('v1', 5_300, 30_000), segmentRow('v2', 65_500, SPAN)]
    })
    await flush()
    const asked = fetch.mock.calls.map((call) => [call[2], call[3].fromMs])
    expect(asked).toEqual([
      ['v1', 5_300],
      ['v1', 15_000],
      ['v1', 25_000],
      ['v2', 65_500],
      ['v2', 75_000],
      ['v2', 85_000],
      ['v2', 95_000]
    ])
  })
})

describe('RecordedFrameStrip: the reads', () => {
  it('keeps at most 4 reads in flight', async () => {
    widthOf(480)
    const pending: Array<(body: ArrayBuffer) => void> = []
    const fetch = vi.fn(() => new Promise<ArrayBuffer>((resolve) => pending.push(resolve)))
    renderStrip({}, fetch as unknown as Fetch)
    await flush()
    expect(fetch).toHaveBeenCalledTimes(4)

    await act(async () => pending[0](keyBody(T0 * 1000)))
    await flush()
    expect(fetch).toHaveBeenCalledTimes(5)
  })

  it('leaves a slot whose read fails empty and draws the rest', async () => {
    widthOf(480)
    const fetch = vi.fn(async (_p: string, _r: string, _a: string, ask: { fromMs: number }) => {
      if (ask.fromMs === 25_000) throw new Error('refused')
      return keyBody((T0 + ask.fromMs) * 1000)
    })
    renderStrip({}, fetch)
    await flush()

    const xs = drawImage.mock.calls.map((call) => call[1])
    expect(xs).toHaveLength(9)
    expect(xs).not.toContain(2 * 48 + 1)
  })

  it('reads each artifact and time once when it draws again', async () => {
    widthOf(480)
    const { fetch, rerender } = renderStrip()
    await flush()
    rerender(
      <FindingFocusContext.Provider value={createFindingFocusStore()}>
        <RecordedFrameStrip
          projectId="p1"
          runId="run-1"
          startedAt={STARTED}
          spanMs={SPAN}
          sensors={[segmentRow('v1', 0, SPAN)]}
          tags={[]}
          onJump={vi.fn()}
          deps={{ fetchFrames: fetch, decoder: { makeDecoder: fakeDecoder } }}
        />
      </FindingFocusContext.Provider>
    )
    await flush()
    expect(fetch).toHaveBeenCalledTimes(10)
  })
})

describe('RecordedFrameStrip: findings', () => {
  it('borders the slot nearest a finding in --err and carries its F tag', async () => {
    widthOf(480)
    const { container } = renderStrip({ tags: [{ findingId: 'f1', fromMs: 36_000, toMs: 40_000 }] })
    await flush()

    const marked = container.querySelectorAll('.recorded-strip__slot--finding')
    expect(marked).toHaveLength(1)
    expect((marked[0] as HTMLElement).style.left).toBe(`${3 * 48}px`)
    expect(marked[0].textContent).toBe('F1')
  })
})

// SOLUSDEV-330 P6-24 (spec 1.15): a converted recording's image segment (codec byte 1 or 2): each
// slot's picture is decoded through the same injected `createImageBitmap` the camera window uses,
// never through the H.264 decoder.
describe('RecordedFrameStrip: image segments', () => {
  /** A frames body of codec `codec` holding one picture. */
  function pictureBody(captureUs: number, codec: 1 | 2): ArrayBuffer {
    const data = codec === 1 ? [0xff, 0xd8, 0xff, 9] : [0x89, 0x50, 0x4e, 0x47]
    const out = new Uint8Array(keyBody(captureUs).byteLength - 5 + data.length)
    const view = new DataView(out.buffer)
    out.set([0x53, 0x56, 0x55, 0x31, 0, codec, 0, 0])
    view.setUint32(8, 9 + data.length)
    out[12] = 1
    view.setBigInt64(13, BigInt(captureUs))
    out.set(data, 21)
    return out.buffer
  }

  it.each([
    [1, 'image/jpeg'],
    [2, 'image/png']
  ] as const)('codec %i draws each slot through createImageBitmap(%s)', async (codec, type) => {
    widthOf(480)
    const blobs: Blob[] = []
    const makeDecoder = vi.fn(fakeDecoder)
    const decoder = {
      makeDecoder,
      createImageBitmap: vi.fn(async (picture: Blob) => {
        blobs.push(picture)
        return { close: vi.fn() }
      }),
      frameOfBitmap: vi.fn((_bitmap: unknown, timestampUs: number) => frame(timestampUs))
    }
    const fetch = vi.fn(async (_p: string, _r: string, _a: string, ask: { fromMs: number }) =>
      pictureBody((T0 + ask.fromMs) * 1000, codec)
    )
    renderStrip({ deps: { fetchFrames: fetch, decoder } })
    await flush()

    expect(drawImage).toHaveBeenCalledTimes(10)
    expect(blobs).toHaveLength(10)
    expect(blobs.every((blob) => blob.type === type)).toBe(true)
    expect(makeDecoder).not.toHaveBeenCalled()
  })
})
