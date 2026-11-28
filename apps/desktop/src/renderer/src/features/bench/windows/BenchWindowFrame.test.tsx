// SOLUSDEV-330 P2-17: the window frame (live-bench.md §6, "The frame", "Greyed window",
// "Identifying"; §13 motion). Presentational: the window passes its freshness and footer.
import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { act, render, screen } from '@testing-library/react'
import { beforeEach, describe, expect, it } from 'vitest'
import { useBenchFindingFocusStore } from '../findings/benchFindingFocusStore'
import { BenchWindowFrame, type BenchWindowFrameProps } from './BenchWindowFrame'
import { footerText } from './benchWindowData'
import { freshnessOf } from './benchStateLines'

const ELBOW = '00000000-0000-4000-8000-000000000012'
const WRIST = '00000000-0000-4000-8000-000000000013'
const NOW = 1_000_000

const css = fs.readFileSync(
  path.join(path.dirname(fileURLToPath(import.meta.url)), 'benchWindows.css'),
  'utf8'
)

function frame(props: Partial<BenchWindowFrameProps> = {}): void {
  render(
    <BenchWindowFrame
      kind="actuator"
      title="elbow · servo A"
      span={3}
      partIds={[ELBOW]}
      findingIds={[]}
      freshness={{ kind: 'fresh' }}
      footer="50 Hz · 0 dropped"
      {...props}
    >
      <span className="bench-window__value">22.0°</span>
    </BenchWindowFrame>
  )
}

const region = (name = 'elbow · servo A'): HTMLElement => screen.getByRole('region', { name })

beforeEach(() => {
  act(() => {
    useBenchFindingFocusStore.getState().resetScope()
    useBenchFindingFocusStore.getState().setFindings([{ id: 'fa', at: 1 }])
  })
})

describe('BenchWindowFrame', () => {
  it('is a section named by its title with the kind word in mono', () => {
    frame()
    const section = region()
    expect(section.tagName).toBe('SECTION')
    const kind = screen.getByText('actuator')
    expect(kind).toHaveClass('bench-window__kind')
    expect(section).toHaveAttribute('data-span', '3')
    expect(section).toHaveAttribute('data-bench-part', ELBOW)
  })

  it('reads sensor for a scalar part', () => {
    frame({ kind: 'scalar', title: 'load cell' })
    expect(screen.getByText('sensor')).toHaveClass('bench-window__kind')
  })

  it('lists every part it holds so a jump can find it', () => {
    frame({ kind: 'actuators', title: 'Actuators · 2', partIds: [ELBOW, WRIST] })
    const section = region('Actuators · 2')
    expect(section).toHaveAttribute('data-bench-part', `${ELBOW} ${WRIST}`)
    expect(document.querySelector(`[data-bench-part~="${WRIST}"]`)).toBe(section)
  })

  it('shows the tags of its findings and takes the finding class', () => {
    frame({ findingIds: ['fa'] })
    expect(screen.getByRole('button', { name: 'Finding F1' })).toBeInTheDocument()
    expect(region()).toHaveClass('bench-window--finding')
  })

  it('shows three tags and +N in its header with eight findings (entry 234)', () => {
    const eight = Array.from({ length: 8 }, (_, i) => `f${i + 1}`)
    act(() => {
      useBenchFindingFocusStore.getState().resetScope()
      useBenchFindingFocusStore.getState().setFindings(eight.map((id, at) => ({ id, at })))
    })
    frame({ findingIds: eight })
    const header = region().querySelector('header')
    const tags = [...(header?.querySelectorAll('.finding-tag') ?? [])].map((t) => t.textContent)
    expect(tags).toEqual(['F1', 'F2', 'F3'])
    expect(screen.getByRole('img', { name: '5 more findings' })).toHaveTextContent('+5')
    expect(header).toContainElement(screen.getByText('actuator'))
  })

  it('has no finding class with no finding', () => {
    frame()
    expect(region()).not.toHaveClass('bench-window--finding')
    expect(screen.queryByRole('button', { name: /Finding/ })).toBeNull()
  })
})

describe('BenchWindowFrame: greyed, identifying and motion', () => {
  it('greys the whole body of a part that stopped streaming and keeps it', () => {
    frame({ freshness: freshnessOf(NOW - 4_000, NOW) })
    const section = region()
    expect(section).toHaveAttribute('data-stale')
    expect(screen.getByText('22.0°').closest('.bench-window__body--stale')).not.toBeNull()
    expect(screen.getByText('last data 4 s ago')).toHaveClass('bench-window__footer')
  })

  it('is still rendered five minutes later', () => {
    frame({ freshness: freshnessOf(NOW - 300_000, NOW) })
    expect(region()).toHaveAttribute('data-stale')
    expect(screen.getByText('last data 5 min ago')).toBeInTheDocument()
  })

  it('reads no data yet when nothing ever arrived, and is not greyed as stopped', () => {
    frame({ freshness: freshnessOf(null, NOW) })
    expect(screen.getByText('no data yet')).toHaveClass('bench-window__footer')
    expect(region()).not.toHaveAttribute('data-stale')
  })

  it('shows its own footer while the data is fresh', () => {
    frame()
    expect(screen.getByText('50 Hz · 0 dropped')).toHaveClass('bench-window__footer')
    expect(region()).not.toHaveAttribute('data-stale')
  })

  it('shows Identifying and only the rate while the part is identified', () => {
    frame({ identifying: true, rateHz: 50 })
    expect(screen.getByText('Identifying')).toBeInTheDocument()
    expect(screen.getByText('50 Hz')).toBeInTheDocument()
    expect(screen.queryByText('22.0°')).toBeNull()
  })

  it('animates only a window added after the screen mounted', () => {
    frame({ enteredAt: NOW + 1, mountedAt: NOW })
    expect(region()).toHaveClass('bench-window--enter')
  })

  it('does not animate a window restored from storage', () => {
    frame({ enteredAt: NOW - 60_000, mountedAt: NOW })
    expect(region()).not.toHaveClass('bench-window--enter')
  })

  it('has a header the screen can move focus to', () => {
    frame()
    const header = region().querySelector('.bench-window__header')
    expect(header).toHaveAttribute('tabindex', '-1')
  })

  it('styles with tokens only, enters with sol-fade-rise and moves nothing under reduced motion', () => {
    expect(css).not.toMatch(/#[0-9a-fA-F]{3,8}\b/)
    expect(css).not.toMatch(/rgba?\(/)
    expect(css).toMatch(/\.bench-window--enter\s*\{[^}]*sol-fade-rise 220ms/)
    expect(css).toMatch(/@media \(prefers-reduced-motion: reduce\)/)
  })
})

// Entry 22: the footer rule is exported, so a Cameras tile reads the same lines as a frame.
describe('footerText', () => {
  it('reads Replay first, then no data yet, then last data, else the window footer', () => {
    const own = '15 fps'
    expect(footerText({ kind: 'none' }, own, 'recording')).toBe('Driven by the recording')
    expect(footerText({ kind: 'none' }, own, 'live')).toBe('no data yet')
    expect(footerText({ kind: 'stale', ms: 4000 }, own, 'live')).toBe('last data 4 s ago')
    expect(footerText({ kind: 'fresh' }, own, 'live')).toBe(own)
    expect(footerText(undefined, null, 'live')).toBeNull()
  })
})

describe('BenchWindowFrame: the greyed stylesheet', () => {
  // Classes and attributes only in these selectors, so specificity is their count.
  const rank = (selector: string): number => (selector.match(/[.[]/g) ?? []).length
  const rules = [...css.replace(/\/\*[\s\S]*?\*\//g, '').matchAll(/([^{}]+)\{([^}]*)\}/g)].map(
    ([, sel, body]) => ({ selectors: sel.split(',').map((s) => s.trim()), body })
  )
  const selectorsOf = (colour: RegExp, keep: (s: string) => boolean): string[] =>
    rules
      .filter((rule) => colour.test(rule.body))
      .flatMap((rule) => rule.selectors)
      .filter(keep)

  it('greys every coloured number: its stale rule outranks the IMU axis and finding tile colours', () => {
    const greyed = selectorsOf(/color:\s*var\(--mut\)/, (s) =>
      s.includes('.bench-window__body--stale')
    )
    const coloured = selectorsOf(/(^|\s|;)color:\s*var\(--(sw|ok|warn|err)\)/, (s) =>
      /\.bench-(imu|tile)__value/.test(s)
    )
    expect(coloured.length).toBeGreaterThanOrEqual(4)
    for (const selector of coloured) {
      const target = selector.match(/\.bench-(imu|tile)__value/)?.[0] ?? ''
      const outranks = greyed.some((s) => s.includes(target) && rank(s) > rank(selector))
      expect(outranks, selector).toBe(true)
    }
  })
})
