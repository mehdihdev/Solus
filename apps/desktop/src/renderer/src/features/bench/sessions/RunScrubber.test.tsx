// SOLUSDEV-330 P6-25: the replay scrubber of a converted recording (live-bench.md §11a V14). The
// round play button plays and pauses; the track is a slider whose value is the playhead; a click
// and a drag on it seek; the arrow keys step 1 s, Page Up / Page Down 10 s, Home and End go to the
// ends; an F mark sits at each finding's first occurrence with its tag; the times read
// `02:14 / 06:12`; under reduced motion nothing moves.
import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { act, fireEvent, render, screen, within } from '@testing-library/react'
import { useState } from 'react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { BENCH_COPY } from '../benchCopy.constants'
import { createFindingFocusStore, FindingFocusContext } from '../findings/benchFindingFocusStore'
import type { RecordedTimelineTag } from './RecordedTimeline'
import { RunScrubber } from './RunScrubber'

const SPAN_MS = 372_000
const COPY = BENCH_COPY.recording.scrubber
const MARKS: RecordedTimelineTag[] = [
  { findingId: 'late', fromMs: 186_000, toMs: 190_000 },
  { findingId: 'early', fromMs: 18_600, toMs: 20_000 }
]

const onPlay = vi.fn()
const onPause = vi.fn()
const onJump = vi.fn()
const seeks: number[] = []

interface HarnessProps {
  start?: number
  playing?: boolean
}

function Harness({ start = 0, playing = false }: HarnessProps): React.JSX.Element {
  const [playheadMs, setPlayhead] = useState(start)
  const [focus] = useState(() => {
    const store = createFindingFocusStore()
    store.getState().setFindings([
      { id: 'early', at: 18_600 },
      { id: 'late', at: 186_000 }
    ])
    return store
  })
  return (
    <FindingFocusContext.Provider value={focus}>
      <RunScrubber
        spanMs={SPAN_MS}
        playheadMs={playheadMs}
        playing={playing}
        marks={MARKS}
        onPlay={onPlay}
        onPause={onPause}
        onSeek={(ms) => {
          seeks.push(ms)
          setPlayhead(ms)
        }}
        onJump={onJump}
      />
    </FindingFocusContext.Provider>
  )
}

const slider = (): HTMLElement => screen.getByRole('slider', { name: COPY.label })

/** The track as a 400 px wide box from x = 100. */
function sized(): HTMLElement {
  const track = slider()
  track.getBoundingClientRect = () =>
    ({ left: 100, width: 400, top: 0, height: 12, right: 500, bottom: 12, x: 100, y: 0 }) as DOMRect
  return track
}

beforeEach(() => {
  vi.clearAllMocks()
  seeks.length = 0
})

describe('RunScrubber: the play button', () => {
  it('plays when paused and pauses when playing', () => {
    const { rerender } = render(<Harness />)
    const button = screen.getByRole('button', { name: COPY.label })
    expect(button).toHaveAttribute('aria-pressed', 'false')
    fireEvent.click(button)
    expect(onPlay).toHaveBeenCalledTimes(1)
    expect(onPause).not.toHaveBeenCalled()

    rerender(<Harness playing />)
    expect(button).toHaveAttribute('aria-pressed', 'true')
    fireEvent.click(button)
    expect(onPause).toHaveBeenCalledTimes(1)
    expect(onPlay).toHaveBeenCalledTimes(1)
  })

  it('shows the label and the legend', () => {
    render(<Harness />)
    expect(screen.getByText(COPY.label)).toBeInTheDocument()
    expect(screen.getByText(COPY.marks)).toBeInTheDocument()
  })
})

describe('RunScrubber: the slider', () => {
  it('holds the playhead as its value, from 0 to the length', () => {
    render(<Harness start={134_000} />)
    expect(slider()).toHaveAttribute('aria-valuemin', '0')
    expect(slider()).toHaveAttribute('aria-valuemax', String(SPAN_MS))
    expect(slider()).toHaveAttribute('aria-valuenow', '134000')
    expect(slider()).toHaveAttribute('aria-valuetext', '02:14 / 06:12')
    expect(slider()).toHaveAttribute('tabindex', '0')
  })

  it('reads the playhead and the length as `02:14 / 06:12`', () => {
    const { container } = render(<Harness start={134_900} />)
    expect(container.querySelector('.run-scrubber__times')?.textContent).toBe(
      COPY.at('02:14', '06:12')
    )
  })

  it('seeks where the track is clicked', () => {
    render(<Harness />)
    fireEvent.pointerDown(sized(), { clientX: 300, pointerId: 1, button: 0 })
    fireEvent.pointerUp(window, { pointerId: 1 })
    expect(seeks).toEqual([SPAN_MS / 2])
    expect(slider()).toHaveAttribute('aria-valuenow', String(SPAN_MS / 2))
  })

  it('follows a drag, clamped to the ends, and stops when the pointer is let go', () => {
    render(<Harness />)
    fireEvent.pointerDown(sized(), { clientX: 200, pointerId: 1, button: 0 })
    fireEvent.pointerMove(window, { clientX: 400, pointerId: 1 })
    fireEvent.pointerMove(window, { clientX: 900, pointerId: 1 })
    fireEvent.pointerMove(window, { clientX: 0, pointerId: 1 })
    fireEvent.pointerUp(window, { pointerId: 1 })
    fireEvent.pointerMove(window, { clientX: 300, pointerId: 1 })
    expect(seeks).toEqual([SPAN_MS / 4, (SPAN_MS * 3) / 4, SPAN_MS, 0])
  })

  it('steps 1 s with the arrow keys and 10 s with Page Up and Page Down', () => {
    render(<Harness start={60_000} />)
    const keys = ['ArrowRight', 'ArrowUp', 'ArrowLeft', 'ArrowDown', 'PageUp', 'PageDown']
    for (const key of keys) fireEvent.keyDown(slider(), { key })
    expect(seeks).toEqual([61_000, 62_000, 61_000, 60_000, 70_000, 60_000])
  })

  it('goes to the start with Home and to the end with End, and never past them', () => {
    render(<Harness start={500} />)
    fireEvent.keyDown(slider(), { key: 'ArrowLeft' })
    fireEvent.keyDown(slider(), { key: 'End' })
    fireEvent.keyDown(slider(), { key: 'PageUp' })
    fireEvent.keyDown(slider(), { key: 'Home' })
    fireEvent.keyDown(slider(), { key: 'Tab' })
    expect(seeks).toEqual([0, SPAN_MS, SPAN_MS, 0])
  })
})

describe('RunScrubber: the F marks', () => {
  it("draws an F mark at each finding's first occurrence with its tag", () => {
    const { container } = render(<Harness />)
    const marks = [...container.querySelectorAll<HTMLElement>('.run-scrubber__mark')]
    expect(marks.map((mark) => [mark.textContent, mark.style.left])).toEqual([
      ['F2', '50%'],
      ['F1', '5%']
    ])
    expect(slider().contains(marks[0])).toBe(false)
  })

  it('jumps to a finding from its mark', () => {
    const { container } = render(<Harness />)
    const bar = container.querySelector('.run-scrubber__bar') as HTMLElement
    act(() =>
      within(bar)
        .getByRole('button', { name: BENCH_COPY.findings.tag('F1') })
        .click()
    )
    expect(onJump).toHaveBeenCalledWith('early')
  })
})

const SHEET = fs.readFileSync(
  path.resolve(path.dirname(fileURLToPath(import.meta.url)), 'recordedSession.css'),
  'utf8'
)

describe('RunScrubber: reduced motion', () => {
  it('moves the thumb and the fill smoothly, and not at all under reduced motion', () => {
    expect(SHEET).toMatch(/\.run-scrubber__thumb[^{]*\{[^}]*transition:/)
    const reduced = SHEET.slice(SHEET.lastIndexOf('@media (prefers-reduced-motion: reduce)'))
    expect(reduced).toMatch(/\.run-scrubber__thumb/)
    expect(reduced).toMatch(/\.run-scrubber__fill/)
    expect(reduced).toMatch(/transition:\s*none/)
  })

  it('places the thumb and the fill at the playhead', () => {
    const { container } = render(<Harness start={SPAN_MS / 4} />)
    const thumb = container.querySelector<HTMLElement>('.run-scrubber__thumb')
    const fill = container.querySelector<HTMLElement>('.run-scrubber__fill')
    expect(thumb?.style.left).toBe('25%')
    expect(fill?.style.width).toBe('25%')
  })
})
