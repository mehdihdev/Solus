// SOLUSDEV-330 P4-10: the session view's timeline (spec 1.15 V1, V3, V4, V6; live-bench.md §11a).
// It draws what it is given: the axis and its ticks, the F tags at their times, the playhead with
// its time label, one line a row, hatched gap ranges; a collapsed group is one summary trace from
// the overview; it fetches nothing (an open row asks its parent through `onOpenRow`).
import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { act, fireEvent, render, screen, within, type RenderResult } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import { BENCH_COPY } from '../benchCopy.constants'
import { FindingFocusContext, createFindingFocusStore } from '../findings/benchFindingFocusStore'
import type { RunOverviewRow, RunSignalWindow, SensorReference } from '../runs/runsApi'
import { RecordedFrameStrip } from './RecordedFrameStrip'
import type { RecordedGroup, RecordedRow } from './recordedSessionModel'
import {
  RecordedTimeline,
  type RecordedTimelineGap,
  type RecordedTimelineProps,
  type RecordedTimelineVideo
} from './RecordedTimeline'

vi.mock('./RecordedFrameStrip', async () => {
  const { createElement } = await import('react')
  return { RecordedFrameStrip: vi.fn(() => createElement('div', { 'data-strip': '' })) }
})

const MINUTE = 60_000
const SHEET = path.join(path.dirname(fileURLToPath(import.meta.url)), 'recordedSession.css')

function signal(deviceId: string, name: string): RunOverviewRow {
  return {
    device_id: deviceId,
    signal: name,
    unit: null,
    count: 6,
    first_at: '2026-11-19T14:05:00Z',
    last_at: '2026-11-19T14:09:00Z',
    min: 0,
    max: 3,
    lo: [0, 1, null, 2],
    hi: [1, 2, null, 3]
  }
}

function row(partId: string, findingIds: string[] = []): RecordedRow {
  return {
    key: `part:${partId}`,
    partId,
    name: `${partId} name`,
    kind: 'actuator',
    deviceId: `d-${partId}`,
    signals: [signal(`d-${partId}`, 'position'), signal(`d-${partId}`, 'current')],
    findingIds
  }
}

const rawRow: RecordedRow = {
  key: 'device:usb:0001',
  partId: null,
  name: 'usb:0001',
  kind: 'raw',
  deviceId: 'usb:0001',
  signals: [signal('usb:0001', 'a')],
  findingIds: []
}

const groups = (): RecordedGroup[] => [
  { key: 'group:Arm', label: 'Arm · 2 parts', rows: [row('p1', ['f1']), row('p2')], open: true },
  { key: 'group:Base', label: 'Base · 2 parts', rows: [row('p3'), row('p4')], open: false },
  { key: 'group:unmapped', label: BENCH_COPY.session.unmapped, rows: [rawRow], open: true }
]

function windowRead(partId: string): RunSignalWindow {
  return {
    from_ms: 0,
    to_ms: 4 * MINUTE,
    bucket_ms: MINUTE,
    source: 'recording',
    truncated: false,
    t0: '2026-11-19T14:05:00Z',
    series: [
      {
        part_id: partId,
        device_id: `d-${partId}`,
        signal: 'position',
        unit: null,
        t_ms: [0, MINUTE, 2 * MINUTE],
        lo: [0, 1, 2],
        hi: [1, 2, 3]
      }
    ]
  }
}

function props(overrides: Partial<RecordedTimelineProps> = {}): RecordedTimelineProps {
  return {
    rows: groups(),
    startedAt: '2026-11-19T14:05:00Z',
    spanMs: 4 * MINUTE,
    bucketMs: MINUTE,
    playheadMs: 2 * MINUTE + 14_300,
    tags: [{ findingId: 'f1', fromMs: MINUTE, toMs: 2 * MINUTE }],
    gaps: [{ fromMs: 3 * MINUTE, toMs: 3 * MINUTE + 30_000, count: 120 }],
    openRows: new Set<string>(),
    windows: new Map<string, RunSignalWindow>(),
    onJump: vi.fn(),
    onOpenRow: vi.fn(),
    onCloseRow: vi.fn(),
    ...overrides
  }
}

interface RtView extends RenderResult {
  given: RecordedTimelineProps
}

function renderTimeline(overrides: Partial<RecordedTimelineProps> = {}): RtView {
  const store = createFindingFocusStore()
  store.getState().setFindings([{ id: 'f1', at: MINUTE }])
  const given = props(overrides)
  const view = render(
    <FindingFocusContext.Provider value={store}>
      <RecordedTimeline {...given} />
    </FindingFocusContext.Provider>
  )
  return { ...view, given }
}

const traceOf = (container: HTMLElement, key: string): Element | null =>
  container.querySelector(`[data-row="${key}"] [data-trace]`)

describe('RecordedTimeline', () => {
  it('draws its title, the axis with ticks and the hint', () => {
    const { container } = renderTimeline()

    expect(screen.getByText(BENCH_COPY.session.timeline)).toBeInTheDocument()
    expect(screen.getByText(BENCH_COPY.session.timelineSub)).toBeInTheDocument()
    expect(screen.getByText(BENCH_COPY.session.hint)).toBeInTheDocument()
    const ticks = [...container.querySelectorAll('[data-tick]')]
    expect(ticks.map((t) => t.textContent)).toEqual([
      '00:00.0',
      '01:00.0',
      '02:00.0',
      '03:00.0',
      '04:00.0'
    ])
    expect((ticks[2] as HTMLElement).style.left).toBe('50%')
  })

  it('draws the F tags at their times and a click on one asks to jump to it', () => {
    const { given } = renderTimeline()

    const tag = screen.getByRole('button', { name: BENCH_COPY.findings.tag('F1') })
    expect(tag).toHaveTextContent('F1')
    expect((tag.closest('[data-tag-at]') as HTMLElement).style.left).toBe('25%')
    fireEvent.click(tag)
    expect(given.onJump).toHaveBeenCalledWith('f1')
  })

  it('places a tag from before the recording at its start', () => {
    renderTimeline({ tags: [{ findingId: 'f1', fromMs: -5_000, toMs: 1_000 }] })

    const tag = screen.getByRole('button', { name: BENCH_COPY.findings.tag('F1') })
    expect((tag.closest('[data-tag-at]') as HTMLElement).style.left).toBe('0%')
  })

  it('draws the playhead at its time with its time label', () => {
    const { container } = renderTimeline()

    const playhead = container.querySelector('[data-playhead]') as HTMLElement
    expect(playhead.style.left).toBe(`${((2 * MINUTE + 14_300) / (4 * MINUTE)) * 100}%`)
    expect(playhead).toHaveTextContent('02:14.3')
  })

  it('draws each gap as a hatched range on the axis with its count as its title', () => {
    const { container } = renderTimeline()

    const gap = container.querySelector('[data-gap]') as HTMLElement
    expect(gap).toHaveAttribute('title', BENCH_COPY.session.gap(120))
    expect(gap.style.left).toBe('75%')
    expect(gap.style.width).toBe('12.5%')
  })

  it('draws an empty axis for a session of no time without failing', () => {
    const { container } = renderTimeline({ spanMs: 0, playheadMs: 0, tags: [], gaps: [] })

    expect(container.querySelectorAll('[data-tick]')).toHaveLength(1)
    expect((container.querySelector('[data-playhead]') as HTMLElement).style.left).toBe('0%')
  })
})

describe('RecordedTimeline groups', () => {
  it('draws one line a row of an open group and tints a finding’s range on its row', () => {
    const { container } = renderTimeline()

    for (const key of ['part:p1', 'part:p2', 'device:usb:0001'])
      expect(traceOf(container, key)).not.toBeNull()
    expect(container.querySelectorAll('[data-row="part:p1"] [data-trace] path')).toHaveLength(1)
    const tint = container.querySelector('[data-row="part:p1"] [data-finding-range]') as HTMLElement
    expect(tint.style.left).toBe('25%')
    expect(tint.style.width).toBe('25%')
    expect(container.querySelector('[data-row="part:p2"] [data-finding-range]')).toBeNull()
  })

  it('draws a collapsed group as one summary trace from the overview, and opens it', () => {
    const { container } = renderTimeline()

    const base = container.querySelector('[data-group="group:Base"]') as HTMLElement
    expect(base.querySelectorAll('[data-trace="summary"]')).toHaveLength(1)
    expect(base.querySelectorAll('[data-trace="summary"] path')).toHaveLength(2)
    expect(traceOf(container, 'part:p3')).toBeNull()
    const header = within(base).getByRole('button', { name: 'Base · 2 parts' })
    expect(header).toHaveAttribute('aria-expanded', 'false')

    fireEvent.click(header)

    expect(header).toHaveAttribute('aria-expanded', 'true')
    expect(traceOf(container, 'part:p3')).not.toBeNull()
    expect(base.querySelector('[data-trace="summary"]')).toBeNull()
  })

  it('collapses an open group from its header', () => {
    const { container } = renderTimeline()

    fireEvent.click(screen.getByRole('button', { name: 'Arm · 2 parts' }))

    expect(traceOf(container, 'part:p1')).toBeNull()
  })

  it('asks its parent to open a part row with the track’s width as points, at most 2,000', () => {
    const { given } = renderTimeline()

    fireEvent.click(screen.getByRole('button', { name: 'p2 name' }))
    expect(given.onOpenRow).toHaveBeenCalledWith('p2', expect.any(Number))
    const points = vi.mocked(given.onOpenRow).mock.calls[0][1]
    expect(points).toBeGreaterThan(0)
    expect(points).toBeLessThanOrEqual(2000)
  })

  it('caps the points at 2,000 on a wide track', () => {
    const wide = vi
      .spyOn(HTMLElement.prototype, 'getBoundingClientRect')
      .mockReturnValue({ width: 3000 } as DOMRect)
    const { given } = renderTimeline()

    act(() => fireEvent.click(screen.getByRole('button', { name: 'p2 name' })))

    expect(given.onOpenRow).toHaveBeenCalledWith('p2', 2000)
    wide.mockRestore()
  })
})

describe('RecordedTimeline rows', () => {
  it('draws an open row from its window read and closes it from its label', () => {
    const { container, given } = renderTimeline({
      openRows: new Set(['p1']),
      windows: new Map([['p1', windowRead('p1')]])
    })

    const label = screen.getByRole('button', { name: 'p1 name' })
    expect(label).toHaveAttribute('aria-expanded', 'true')
    expect(container.querySelector('[data-row="part:p1"] [data-trace="window"]')).not.toBeNull()
    fireEvent.click(label)
    expect(given.onCloseRow).toHaveBeenCalledWith('p1')
    expect(given.onOpenRow).not.toHaveBeenCalled()
  })

  it('draws a window that counts from its own earlier t0 on the started_at axis', () => {
    const read = windowRead('p1')
    const lagging: RunSignalWindow = {
      ...read,
      t0: '2026-11-19T14:04:57Z',
      series: [{ ...read.series[0], t_ms: [0, 3000, 3000 + MINUTE], lo: [5, 0, 2], hi: [5, 2, 2] }]
    }
    const { container } = renderTimeline({
      openRows: new Set(['p1']),
      windows: new Map([['p1', lagging]])
    })

    const paths = [...container.querySelectorAll('[data-row="part:p1"] [data-trace="window"] path')]
    const mid = paths[1].getAttribute('d') ?? ''
    // 3 s before started_at is before the axis: left out; started_at is x 0, a minute is x 250.
    expect(mid.split(' L').map((step) => step.replace(/^M/, '').split(' ')[0])).toEqual([
      '0.0',
      '250.0'
    ])
  })

  it('draws an open row from the overview while its window read has not come', () => {
    const { container } = renderTimeline({ openRows: new Set(['p1']) })

    expect(container.querySelector('[data-row="part:p1"] [data-trace="overview"]')).not.toBeNull()
  })

  it('gives a raw row a plain label that does not open', () => {
    renderTimeline()

    expect(screen.queryByRole('button', { name: 'usb:0001' })).toBeNull()
    expect(screen.getByText('usb:0001')).toBeInTheDocument()
  })

  it('draws no group header for a session of one row', () => {
    const one: RecordedGroup[] = [
      { key: 'group:other', label: 'Other · 1 part', rows: [row('p1')], open: true }
    ]
    const { container } = renderTimeline({ rows: one })

    expect(screen.queryByRole('button', { name: 'Other · 1 part' })).toBeNull()
    expect(traceOf(container, 'part:p1')).not.toBeNull()
  })

  it('renders a row name as text, never as markup', () => {
    const named = { ...row('p1'), name: '<b>elbow</b>' }
    const { container } = renderTimeline({
      rows: [{ key: 'g', label: 'g', rows: [named, row('p2')], open: true }]
    })

    expect(screen.getByRole('button', { name: '<b>elbow</b>' })).toBeInTheDocument()
    expect(container.querySelector('b')).toBeNull()
  })
})

// SOLUSDEV-330 P5-16 RV2, RV4: a camera row draws its frame strip from its own camera rows, keeps
// its measure traces under it when opened, and the run's video gaps as hatched ranges on it.
const CAM_STARTED = '2026-11-19T14:05:00Z'
const cameraRow: RecordedRow = {
  key: 'part:cam',
  partId: 'cam',
  name: 'bench_cam',
  kind: 'camera',
  deviceId: 'usb:CAM',
  signals: [signal('usb:CAM', 'brightness')],
  findingIds: ['f1']
}
const camSensor = (artifactId: string, deviceId: string, minute: number): SensorReference => ({
  artifact_id: artifactId,
  timestamp: CAM_STARTED,
  kind: 'camera',
  device_id: deviceId,
  segment: {
    from_at: new Date(Date.parse(CAM_STARTED) + minute * MINUTE).toISOString(),
    to_at: new Date(Date.parse(CAM_STARTED) + (minute + 1) * MINUTE).toISOString(),
    codec: 'avc1.42E01F',
    producer: 'solus-desktop'
  }
})
const CAM_SENSORS = [
  camSensor('v2', 'usb:CAM', 1),
  camSensor('o1', 'usb:OTHER', 0),
  camSensor('v1', 'usb:CAM', 0),
  { ...camSensor('l1', 'usb:CAM', 2), kind: 'lidar' as const }
]
const video = (gaps: RecordedTimelineGap[] = []): RecordedTimelineVideo => ({
  projectId: 'p1',
  runId: 'run-1',
  sensors: CAM_SENSORS,
  gaps
})
const withCamera = (): RecordedGroup[] => [
  { key: 'g', label: 'g', rows: [cameraRow, row('p2')], open: true }
]

describe('RecordedTimeline: a camera row', () => {
  const STARTED = CAM_STARTED
  const strip = vi.mocked(RecordedFrameStrip)

  it('renders the frame strip with its own camera rows in time order and its findings', () => {
    strip.mockClear()
    renderTimeline({ rows: withCamera(), video: video() })

    expect(strip).toHaveBeenCalledTimes(1)
    const given = strip.mock.calls[0][0]
    expect(given.sensors.map((s) => s.artifact_id)).toEqual(['v1', 'v2'])
    expect(given).toMatchObject({
      projectId: 'p1',
      runId: 'run-1',
      startedAt: STARTED,
      spanMs: 4 * MINUTE,
      tags: [{ findingId: 'f1', fromMs: MINUTE, toMs: 2 * MINUTE }]
    })
  })

  it('keeps its measure traces under the strip only when opened', () => {
    const closed = renderTimeline({ rows: withCamera(), video: video() })
    expect(closed.container.querySelector('[data-row="part:cam"] [data-strip]')).not.toBeNull()
    expect(traceOf(closed.container, 'part:cam')).toBeNull()
    closed.unmount()

    const { container } = renderTimeline({
      rows: withCamera(),
      video: video(),
      openRows: new Set(['cam'])
    })
    expect(container.querySelector('[data-row="part:cam"] [data-trace="overview"]')).not.toBeNull()
  })

  it('leaves a scalar row as it was', () => {
    const { container } = renderTimeline({ rows: withCamera(), video: video() })
    expect(container.querySelector('[data-row="part:p2"] [data-strip]')).toBeNull()
    expect(traceOf(container, 'part:p2')).not.toBeNull()
  })
})

describe('RecordedTimeline: a camera row and the video gaps', () => {
  it('draws each video gap as a hatched range on the camera row with its count as its title', () => {
    const { container } = renderTimeline({
      rows: withCamera(),
      video: video([{ fromMs: MINUTE, toMs: 2 * MINUTE, count: 42 }])
    })

    const gap = container.querySelector('[data-row="part:cam"] [data-video-gap]') as HTMLElement
    expect(gap).toHaveAttribute('title', BENCH_COPY.session.videoGap(42))
    expect(gap).toHaveClass('recorded-timeline__video-gap')
    expect(gap.style.left).toBe('25%')
    expect(gap.style.width).toBe('25%')
    expect(container.querySelector('[data-row="part:p2"] [data-video-gap]')).toBeNull()
  })

  // Entry 21: a video gap names no camera, so with several camera rows its title says it is the
  // run's, on every camera row.
  it("titles the gap as the run's, on every camera row, when the session has several", () => {
    const second: RecordedRow = { ...cameraRow, key: 'part:cam2', partId: 'cam2', findingIds: [] }
    const { container } = renderTimeline({
      rows: [
        { key: 'g', label: 'g', rows: [cameraRow, row('p2')], open: true },
        { key: 'h', label: 'h', rows: [{ ...second, deviceId: 'usb:OTHER' }], open: true }
      ],
      video: video([{ fromMs: MINUTE, toMs: 2 * MINUTE, count: 1 }])
    })

    for (const key of ['part:cam', 'part:cam2']) {
      const gap = container.querySelector(`[data-row="${key}"] [data-video-gap]`)
      expect(gap, key).toHaveAttribute('title', BENCH_COPY.session.videoGapShared(1))
    }
    expect(container.querySelectorAll('[data-video-gap]')).toHaveLength(2)
    expect(container.querySelector('[data-row="part:p2"] [data-video-gap]')).toBeNull()
  })

  it('draws a camera row with no video as any row', () => {
    const { container } = renderTimeline({ rows: withCamera() })
    expect(container.querySelector('[data-strip]')).toBeNull()
    expect(traceOf(container, 'part:cam')).not.toBeNull()
  })
})

describe('the session view stylesheet', () => {
  const rules = fs.readFileSync(SHEET, 'utf8').replace(/\/\*[\s\S]*?\*\//g, '')

  it('takes no colour literal', () => {
    expect(rules).not.toMatch(/#[0-9a-fA-F]{3,8}\b/)
    expect(rules).not.toMatch(/\b(rgba?|hsla?)\(/)
  })

  it('has a reduced-motion block for what it animates and no viewport rule', () => {
    expect(rules).toMatch(/\btransition\b/)
    expect(rules).toMatch(/@media \(prefers-reduced-motion: reduce\)/)
    expect(rules).not.toMatch(/@media\s*\(\s*max-width/)
  })
})
