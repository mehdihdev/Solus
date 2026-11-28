// SOLUSDEV-330 P4-12: the session view's findings (spec 1.15 V1 to V3; live-bench.md §11a). One
// button a finding: its tag, its time counted from `started_at` (or `before the recording`,
// `time not recorded`, `<start> onward`), its title and one sentence; names and headlines as text.
import { fireEvent, render, screen, within } from '@testing-library/react'
import type { ReactNode } from 'react'
import { describe, expect, it, vi } from 'vitest'
import { BENCH_COPY } from '../benchCopy.constants'
import { createFindingFocusStore, FindingFocusContext } from '../findings/benchFindingFocusStore'
import type { RunFindingRecord, WriteUpLine } from '../runs/runsApi'
import { orderedFindings, recordedFindingTimes, sessionTimeWords } from './recordedFindingOrder'
import { RecordedFindings } from './RecordedFindings'

const STARTED = '2026-11-19T14:05:00.000Z'
const SPAN = 300_000
const at = (ms: number): string => new Date(Date.parse(STARTED) + ms).toISOString()

function finding(
  id: string,
  occurrences: Array<[number, number]>,
  headline: string | null = `${id} headline`
): RunFindingRecord {
  return {
    finding_id: id,
    rule_id: 'over_current',
    subjects: ['part-a'],
    severity: 'warning',
    count: occurrences.length,
    first_seen: STARTED,
    last_seen: STARTED,
    headline,
    occurrences: occurrences.map(([from, to]) => ({
      from_at: at(from),
      to_at: at(to),
      derived: false
    }))
  }
}

function line(text: string, findingId: string | null): WriteUpLine {
  return { text, fact_ids: ['f1'], part_ids: [], finding_id: findingId, from_ms: null, to_ms: null }
}

function renderFindings(
  findings: RunFindingRecord[],
  lines: WriteUpLine[] = [],
  onJump = vi.fn()
): { onJump: ReturnType<typeof vi.fn>; container: HTMLElement } {
  const store = createFindingFocusStore()
  store.getState().setFindings(
    orderedFindings(findings, STARTED).map((f) => ({
      id: f.finding_id,
      at: recordedFindingTimes(f, STARTED)?.fromMs ?? Number.POSITIVE_INFINITY
    }))
  )
  const wrap = ({ children }: { children: ReactNode }): React.JSX.Element => (
    <FindingFocusContext.Provider value={store}>{children}</FindingFocusContext.Provider>
  )
  const { container } = render(
    <RecordedFindings
      findings={findings}
      startedAt={STARTED}
      spanMs={SPAN}
      lines={lines}
      onJump={onJump}
    />,
    { wrapper: wrap }
  )
  return { onJump, container }
}

describe('sessionTimeWords', () => {
  it('reads a time from the start, before it, unknown, or onward to the end', () => {
    expect(sessionTimeWords(134_300, 140_000, SPAN)).toBe('02:14.3')
    expect(sessionTimeWords(-2000, 1000, SPAN)).toBe(BENCH_COPY.session.beforeRecording)
    expect(sessionTimeWords(null, null, SPAN)).toBe(BENCH_COPY.session.timeNotRecorded)
    expect(sessionTimeWords(200_000, SPAN - 500, SPAN)).toBe(BENCH_COPY.session.onward('03:20.0'))
  })

  it('reads onward only for an occurrence longer than 10 s that ends within 1 s of the end', () => {
    expect(sessionTimeWords(SPAN - 5000, SPAN, SPAN)).toBe('04:55.0')
    expect(sessionTimeWords(100_000, SPAN - 1500, SPAN)).toBe('01:40.0')
    expect(sessionTimeWords(100_000, null, SPAN)).toBe('01:40.0')
  })
})

describe('recordedFindingTimes and orderedFindings', () => {
  it('takes the first occurrence, whatever order the server listed them in', () => {
    const f = finding('a', [
      [90_000, 91_000],
      [10_000, 12_000]
    ])
    expect(recordedFindingTimes(f, STARTED)).toEqual({ fromMs: 10_000, toMs: 12_000 })
    expect(recordedFindingTimes(finding('b', []), STARTED)).toBeNull()
  })

  it('orders by the first occurrence, a finding with none last', () => {
    const order = orderedFindings(
      [finding('none', []), finding('late', [[50_000, 51_000]]), finding('early', [[1, 2]])],
      STARTED
    ).map((f) => f.finding_id)
    expect(order).toEqual(['early', 'late', 'none'])
  })
})

describe('RecordedFindings', () => {
  it('heads the block with the count and lists F1.. in time order with exact times', () => {
    renderFindings([finding('late', [[134_300, 140_000]]), finding('early', [[5_000, 6_000]])])
    const block = screen.getByRole('region', { name: BENCH_COPY.session.findings(2) })

    expect(within(block).getByText(BENCH_COPY.session.clickToJump)).toBeInTheDocument()
    const items = within(block).getAllByRole('listitem')
    expect(items.map((item) => item.textContent)).toEqual([
      'F100:05.0early headline',
      'F202:14.3late headline'
    ])
  })

  it('reads before the recording, time not recorded and onward', () => {
    renderFindings([
      finding('before', [[-3000, 2000]]),
      finding('unknown', []),
      finding('onward', [[200_000, SPAN]])
    ])

    expect(screen.getByText(BENCH_COPY.session.beforeRecording)).toBeInTheDocument()
    expect(screen.getByText(BENCH_COPY.session.timeNotRecorded)).toBeInTheDocument()
    expect(screen.getByText(BENCH_COPY.session.onward('03:20.0'))).toBeInTheDocument()
  })

  it('says No findings when the session has none', () => {
    renderFindings([])
    const block = screen.getByRole('region', { name: BENCH_COPY.session.findings(0) })

    expect(within(block).getByText(BENCH_COPY.session.noFindings)).toBeInTheDocument()
    expect(within(block).queryByRole('listitem')).toBeNull()
    expect(within(block).queryByText(BENCH_COPY.session.clickToJump)).toBeNull()
  })

  it('jumps from the finding’s button and from its tag', () => {
    const { onJump } = renderFindings([finding('a', [[1000, 2000]])])

    fireEvent.click(screen.getByRole('button', { name: /a headline/ }))
    fireEvent.click(screen.getByRole('button', { name: BENCH_COPY.findings.tag('F1') }))
    expect(onJump.mock.calls).toEqual([['a'], ['a']])
  })

  it('adds the write-up’s sentence about the finding when it says more than the title', () => {
    renderFindings(
      [finding('a', [[1000, 2000]]), finding('b', [[3000, 4000]])],
      [line('a headline', 'a'), line('servo A drew 1.6 A while lifting.', 'b'), line('x', null)]
    )

    expect(screen.getAllByText('a headline')).toHaveLength(1)
    expect(screen.getByText('servo A drew 1.6 A while lifting.')).toBeInTheDocument()
    expect(screen.queryByText('x')).toBeNull()
  })

  it('titles a finding with no headline by its rule', () => {
    renderFindings([finding('a', [[1000, 2000]], null)])
    expect(screen.getByText('over current')).toBeInTheDocument()
  })

  it('renders a headline and a sentence as text, never as markup', () => {
    const { container } = renderFindings(
      [finding('a', [[1000, 2000]], '<b>bold</b> headline')],
      [line('<img src=x onerror=alert(1)> said', 'a')]
    )

    expect(screen.getByText('<b>bold</b> headline')).toBeInTheDocument()
    expect(screen.getByText('<img src=x onerror=alert(1)> said')).toBeInTheDocument()
    expect(container.querySelector('b')).toBeNull()
    expect(container.querySelector('img')).toBeNull()
  })
})
