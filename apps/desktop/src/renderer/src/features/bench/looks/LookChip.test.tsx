// SOLUSDEV-330 P7-17: the "SOL is watching" chip (spec 1.17; live-bench.md §6, C5: wrist_cam).
// It reads the look status store: `SOL is watching` while a look reads this camera,
// `Watching · m:ss` during a watch, nothing otherwise; its title is the tooltip with the note's
// words. Fixed copy only, as text; its pulse has a reduced-motion block.
import { act, render, screen } from '@testing-library/react'
import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { BenchSession } from '../../../lib/api/resources'
import { BENCH_COPY } from '../benchCopy.constants'
import { LookChip } from './LookChip'
import { useLookStatusStore } from './lookStatusStore'

const CAM = '00000000-0000-4000-8000-0000000000c1'
const OTHER = '00000000-0000-4000-8000-0000000000c2'
const NOW = new Date('2026-11-22T10:00:18Z')
const { look } = BENCH_COPY

const LOOKS = {
  used: 3,
  cap: 40,
  cadence_s: 5,
  test_running: true,
  in_flight: CAM,
  watching: null,
  watching_until: null,
  last_at: null,
  note: null
}

function feed(
  looks: Record<string, unknown>,
  calls: Record<string, number> = { look: 3, narrator: 2 }
): void {
  const session = {
    id: 's1',
    provider: 'local_media',
    status: 'active',
    subject: { kind: 'parts', root_id: null, name: 'Cameras', part_ids: [CAM, OTHER] },
    looks,
    model_calls: calls
  } as unknown as BenchSession
  act(() => useLookStatusStore.getState().setFrom([session]))
}

beforeEach(() => {
  vi.useFakeTimers({ toFake: ['Date'] })
  vi.setSystemTime(NOW)
})

afterEach(() => {
  act(() => useLookStatusStore.getState().setFrom(null))
  vi.useRealTimers()
})

describe('LookChip', () => {
  it('reads SOL is watching while a look reads this camera', () => {
    feed(LOOKS)
    render(<LookChip partId={CAM} />)
    const chip = screen.getByText(look.watching)
    expect(chip).toHaveAttribute('title', look.tooltip(3, 40, 5))
    expect(chip.getAttribute('title')).toBe('SOL looked 3 of 40 times · 5 model calls')
  })

  it('reads the seconds left during a watch', () => {
    feed({ ...LOOKS, in_flight: null, watching: CAM, watching_until: '2026-11-22T10:01:00Z' })
    render(<LookChip partId={CAM} />)
    expect(screen.getByText('Watching · 0:42')).toBeInTheDocument()
  })

  it('counts the seconds down on its own clock, with no render from outside', () => {
    vi.useRealTimers()
    vi.useFakeTimers({ toFake: ['Date', 'setInterval', 'clearInterval'] })
    vi.setSystemTime(NOW)
    feed({ ...LOOKS, in_flight: null, watching: CAM, watching_until: '2026-11-22T10:01:00Z' })
    render(<LookChip partId={CAM} />)
    expect(screen.getByText('Watching · 0:42')).toBeInTheDocument()
    act(() => vi.advanceTimersByTime(1000))
    expect(screen.getByText('Watching · 0:41')).toBeInTheDocument()
  })

  it('reads minutes past a minute left, and rounds a part second up', () => {
    feed({ ...LOOKS, in_flight: null, watching: CAM, watching_until: '2026-11-22T10:01:20.500Z' })
    render(<LookChip partId={CAM} />)
    expect(screen.getByText('Watching · 1:03')).toBeInTheDocument()
  })

  it('shows nothing for a camera no look reads, after a watch, and with no looks', () => {
    feed(LOOKS)
    const { container, rerender } = render(<LookChip partId={OTHER} />)
    expect(container).toBeEmptyDOMElement()
    feed({ ...LOOKS, in_flight: null, watching: CAM, watching_until: '2026-11-22T10:00:00Z' })
    rerender(<LookChip partId={CAM} />)
    expect(container).toBeEmptyDOMElement()
    act(() => useLookStatusStore.getState().setFrom(null))
    rerender(<LookChip partId={CAM} />)
    expect(container).toBeEmptyDOMElement()
  })

  it("adds the note's words to the title after a ·", () => {
    feed({ ...LOOKS, note: 'rate_limited' }, { look: 1 })
    render(<LookChip partId={CAM} />)
    expect(screen.getByText(look.watching)).toHaveAttribute(
      'title',
      'SOL looked 3 of 40 times · 1 model call · SOL is waiting: too many model calls this minute'
    )
  })

  it('draws text only: no markup inside the chip', () => {
    feed(LOOKS)
    render(<LookChip partId={CAM} />)
    const chip = screen.getByText(look.watching)
    expect(chip.children).toHaveLength(0)
    expect(chip.textContent).toBe(look.watching)
  })

  it("its sheet gives the chip's pulse a reduced-motion block", () => {
    const dir = path.dirname(fileURLToPath(import.meta.url))
    const css = fs.readFileSync(path.join(dir, 'looks.css'), 'utf8')
    expect(css).toMatch(/\.bench-look-chip[^{]*\{[^}]*animation:\s*sol-pulse/)
    const reduced = css.slice(css.indexOf('@media (prefers-reduced-motion: reduce)'))
    expect(reduced).toMatch(/\.bench-look-chip[^{]*\{[^}]*animation:\s*none/)
  })
})
