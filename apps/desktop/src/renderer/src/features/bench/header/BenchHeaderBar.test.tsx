// SOLUSDEV-330 P2-18: the bench header (live-bench.md §3, §15): what an empty bench, a live bench
// and a run view show, and the one message slot that never pushes the grid down.
import { act, cleanup, fireEvent, render, screen, within } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { getFinding, type Finding } from '../../../lib/api/findings'
import { BENCH_COPY } from '../benchCopy.constants'
import type { BenchItem, BenchView, PartView } from '../benchScreen.types'
import { useBenchFindingFocusStore } from '../findings/benchFindingFocusStore'
import { benchParts } from '../layout/benchBoardModel'
import { BenchHeaderBar, type BenchHeaderBarProps, type BenchHeaderMessage } from './BenchHeaderBar'

// A finding handed over to a bench that does not hold it is read by id: never over the network.
vi.mock('../../../lib/api/findings', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../../lib/api/findings')>()),
  getFinding: vi.fn(() => new Promise<Finding>(() => undefined))
}))
const getFindingMock = vi.mocked(getFinding)

const imu: PartView = {
  entity_id: 'imu',
  name: 'imu',
  model: null,
  root_id: 'imu',
  robot_id: null,
  robot_name: null,
  robot_in_graph: null,
  in_graph: true,
  plain: false,
  device_keys: [],
  channels: [],
  limits: [],
  bands: [],
  status: { kind: 'connected', at: null, session_id: 's1' },
  subassembly: null,
  cad_node_id: null,
  truncated: false
}

const finding: Finding = {
  id: 'f1',
  rule_id: 'stream_gap',
  severity: 'warning',
  source: 'observer',
  status: 'open',
  headline: 'imu stream gap',
  explanation: '',
  detail: null,
  subjects: ['imu'],
  evidence: {},
  count: 1,
  first_seen: '2026-11-18T10:00:00Z',
  last_seen: '2026-11-18T10:00:00Z',
  matrix_cell: null,
  domain: null,
  dismissed_until: null,
  created_at: '2026-11-18T10:00:00Z',
  updated_at: '2026-11-18T10:00:00Z'
}

const onBench: BenchItem[] = [{ id: 'imu', kind: 'part', via: 'menu', added_at: 1 }]

function props(
  items: BenchItem[],
  extra: Partial<BenchHeaderBarProps> = {},
  findings: Finding[] = []
): BenchHeaderBarProps {
  const parts = benchParts({ items }, [imu], []).parts
  const view: BenchView = { kind: 'live' }
  return {
    view,
    onBackToLive: vi.fn(),
    onAdd: vi.fn(),
    picker: {
      items,
      views: [imu],
      parts,
      findingsByPart: new Map(),
      onChoose: vi.fn(),
      onTakeOff: vi.fn(),
      onTakeOffPart: vi.fn()
    },
    status: {
      parts,
      freshPartIds: new Set(['imu']),
      openConnections: 1,
      endedConnections: 0
    },
    findings: { projectId: 'p1', findings, onJump: vi.fn(), onChanged: vi.fn() },
    record: { startedAt: null, canRecord: true, onStart: vi.fn(), onStop: vi.fn() },
    ...extra
  }
}

function renderInColumn(p: BenchHeaderBarProps): { column: HTMLElement; header: HTMLElement } {
  const { container } = render(
    <div data-testid="column">
      <BenchHeaderBar {...p} />
      <div data-testid="grid" />
    </div>
  )
  const header = container.querySelector('header')
  if (!header) throw new Error('no header')
  return { column: screen.getByTestId('column'), header }
}

beforeEach(() => {
  getFindingMock.mockClear()
  act(() => {
    useBenchFindingFocusStore.getState().resetScope()
    useBenchFindingFocusStore.getState().setFindings([{ id: 'f1', at: 1 }])
  })
})

describe('BenchHeaderBar', () => {
  it('shows only + Add on an empty bench', () => {
    const p = props([])
    const { header } = renderInColumn(p)
    const buttons = within(header).getAllByRole('button')
    expect(buttons).toHaveLength(1)
    expect(buttons[0]).toHaveTextContent('+ Add')
    fireEvent.click(buttons[0])
    expect(p.onAdd).toHaveBeenCalledTimes(1)
    expect(within(header).queryByText('Not connected')).toBeNull()
  })

  it('shows the picker, the status, the findings when any, Record and + Add with items', () => {
    const { header } = renderInColumn(props(onBench, {}, [finding]))
    expect(within(header).getByRole('button', { name: 'imu' })).toBeInTheDocument()
    expect(within(header).getByText('Live · 1 part')).toBeInTheDocument()
    expect(within(header).getByRole('button', { name: '1 finding' })).toBeInTheDocument()
    expect(within(header).getByRole('button', { name: 'Record' })).toBeInTheDocument()
    expect(within(header).getByRole('button', { name: '+ Add' })).toBeInTheDocument()
  })

  it('leaves the findings chip out with no finding', () => {
    const { header } = renderInColumn(props(onBench))
    expect(within(header).queryByRole('button', { name: /finding/ })).toBeNull()
    expect(within(header).getByRole('button', { name: 'Record' })).toBeInTheDocument()
  })

  it('shows Session · <name> and Back to live only in a run view', () => {
    const p = props(onBench, { view: { kind: 'run', runId: 'r1' }, runName: 'Baseline' }, [finding])
    const { header } = renderInColumn(p)
    expect(within(header).getByText('Session · Baseline')).toBeInTheDocument()
    const buttons = within(header).getAllByRole('button')
    expect(buttons).toHaveLength(1)
    expect(buttons[0]).toHaveTextContent('Back to live')
    fireEvent.click(buttons[0])
    expect(p.onBackToLive).toHaveBeenCalledTimes(1)
  })
})

describe('BenchHeaderBar: the Stop of a running routine (SOLUSDEV-326 P8)', () => {
  const stop = <button type="button">Stop</button>

  it('draws the Stop the screen hands it last in the live header, after its own controls', () => {
    const { header } = renderInColumn(props(onBench, { routineStop: stop }))
    const names = within(header)
      .getAllByRole('button')
      .map((button) => button.textContent)
    // hardware-onboarding.md: it sits in the Tab order after the header's own controls
    expect(names.at(-1)).toBe('Stop')
    expect(names).toContain('+ Add')
    expect(names).toContain('Record')
  })

  it('draws it on an empty bench and in a run view too: Stop always lands', () => {
    const empty = renderInColumn(props([], { routineStop: stop }))
    expect(within(empty.header).getByRole('button', { name: 'Stop' })).toBeInTheDocument()
    cleanup()
    const run = renderInColumn(
      props(onBench, { view: { kind: 'run', runId: 'r1' }, runName: 'reach', routineStop: stop })
    )
    const names = within(run.header)
      .getAllByRole('button')
      .map((button) => button.textContent)
    expect(names).toEqual(['Back to live', 'Stop'])
  })

  it('draws no Stop when the screen hands it none', () => {
    const { header } = renderInColumn(props(onBench))
    expect(within(header).queryByRole('button', { name: 'Stop' })).toBeNull()
    expect(header.querySelector('.bench-header__routine-stop')).toBeNull()
  })

  it('keeps the slot for a control that draws nothing yet (no routine running)', () => {
    const Quiet = (): null => null
    const { header } = renderInColumn(props(onBench, { routineStop: <Quiet /> }))
    const slot = header.querySelector('.bench-header__routine-stop')
    // empty, so the stylesheet hides it and the header's gap does not count it
    expect(slot).not.toBeNull()
    expect(slot?.childElementCount).toBe(0)
  })
})

describe('BenchHeaderBar: the run chip and the recording note (V9)', () => {
  it('shows the run’s findings chip with its count in a run view, and no more buttons', () => {
    const run: BenchView = { kind: 'run', runId: 'r1' }
    const { header } = renderInColumn(
      props(onBench, { view: run, runName: 'Baseline', runFindings: 2 })
    )
    expect(within(header).getByText(BENCH_COPY.findings.chip(2))).toBeInTheDocument()
    expect(within(header).getAllByRole('button')).toHaveLength(1)
  })

  it('counts one finding as 1 finding and draws no chip for none or an unread count', () => {
    const run: BenchView = { kind: 'run', runId: 'r1' }
    const one = renderInColumn(props(onBench, { view: run, runName: 'Baseline', runFindings: 1 }))
    expect(within(one.header).getByText('1 finding')).toBeInTheDocument()
    cleanup()
    for (const runFindings of [0, undefined]) {
      const { header } = renderInColumn(
        props(onBench, { view: run, runName: 'Baseline', runFindings })
      )
      expect(within(header).queryByText(/finding/)).toBeNull()
      cleanup()
    }
  })
})

describe('BenchHeaderBar: a converted recording (P6)', () => {
  it('a converted recording reads File · <name> in the --sw tone, the findings chip beside it', () => {
    const run: BenchView = { kind: 'run', runId: 'r1' }
    const { header } = renderInColumn(
      props(onBench, { view: run, runName: 'Baseline', runFile: 'run_0412.mcap', runFindings: 2 })
    )
    const file = within(header).getByText(BENCH_COPY.recording.headerFile('run_0412.mcap'))
    expect(file).toHaveClass('bench-header__file')
    expect(within(header).queryByText('Session · Baseline')).toBeNull()
    const chip = within(header).getByText(BENCH_COPY.findings.chip(2))
    expect(file.parentElement).toBe(chip.closest('.bench-findings-chip')?.parentElement)
    expect(within(header).getAllByRole('button')).toHaveLength(1)
  })

  it('a recorded session keeps its header: no file chip without a file name', () => {
    const run: BenchView = { kind: 'run', runId: 'r1' }
    for (const runFile of [null, undefined]) {
      const { header } = renderInColumn(props(onBench, { view: run, runName: 'Baseline', runFile }))
      expect(within(header).getByText('Session · Baseline')).toBeInTheDocument()
      expect(within(header).queryByText(/^File · /)).toBeNull()
      cleanup()
    }
  })

  it('a file name is text: one named like markup renders as text', () => {
    const evil = '<img src=x onerror=alert(1)>'
    const run: BenchView = { kind: 'run', runId: 'r1' }
    const { header } = renderInColumn(props(onBench, { view: run, runFile: evil }))
    expect(header.querySelector('img')).toBeNull()
    expect(within(header).getByText(BENCH_COPY.recording.headerFile(evil))).toBeInTheDocument()
  })
})

describe('BenchHeaderBar: the live header and the recording note (V9)', () => {
  it('leaves the run chip out of the live header', () => {
    const { header } = renderInColumn(props(onBench, { runFindings: 3 }))
    expect(within(header).queryByText(BENCH_COPY.findings.chip(3))).toBeNull()
  })

  it('says an overview-only recording beside the timer, and nothing new for a full one', () => {
    const recording = { startedAt: '2026-11-18T10:00:00Z', canRecord: true }
    const base = props(onBench)
    const record = { ...base.record, ...recording }
    const only = renderInColumn({ ...base, record, overviewOnly: 'project_cap' })
    expect(within(only.header).getByRole('timer')).toBeInTheDocument()
    expect(
      within(only.header).getByText(BENCH_COPY.session.recordingOverviewOnly)
    ).toBeInTheDocument()
    cleanup()

    const full = renderInColumn({ ...base, record, overviewOnly: null })
    expect(within(full.header).getByRole('timer')).toBeInTheDocument()
    expect(within(full.header).queryByText(/overview only|Full rate is off/)).toBeNull()
  })

  it('says why: a refused spool names the recording folder, never the project cap', () => {
    const base = props(onBench)
    const record = { ...base.record, startedAt: '2026-11-18T10:00:00Z', canRecord: true }
    const spool = renderInColumn({ ...base, record, overviewOnly: 'spool_unavailable' })
    expect(
      within(spool.header).getByText(BENCH_COPY.session.recordingSpoolUnavailable)
    ).toBeInTheDocument()
    expect(within(spool.header).queryByText(/20 GiB/)).toBeNull()
    cleanup()

    const unstated = renderInColumn({ ...base, record, overviewOnly: 'unstated' })
    expect(
      within(unstated.header).getByText(BENCH_COPY.session.recordingOverviewOnlyUnstated)
    ).toBeInTheDocument()
    expect(within(unstated.header).queryByText(/20 GiB/)).toBeNull()
  })

  it('says nothing about overview-only when no recording runs', () => {
    const { header } = renderInColumn(props(onBench, { overviewOnly: 'project_cap' }))
    expect(within(header).queryByText(BENCH_COPY.session.recordingOverviewOnly)).toBeNull()
  })
})

describe('BenchHeaderBar: the message slot', () => {
  it('shows an error in the slot as an alert inside the header, adding nothing above the grid', () => {
    const message: BenchHeaderMessage = {
      text: 'The bench could not load its parts.',
      tone: 'error',
      action: { label: 'Retry', onClick: vi.fn() }
    }
    const { column, header } = renderInColumn(props(onBench, { message }))
    const alert = within(header).getByRole('alert')
    expect(alert).toHaveTextContent('The bench could not load its parts.')
    expect(alert).toHaveAttribute('title', 'The bench could not load its parts.')
    fireEvent.click(within(header).getByRole('button', { name: 'Retry' }))
    expect(message.action?.onClick).toHaveBeenCalledTimes(1)
    expect(column.children).toHaveLength(2)
    expect(column.children[0]).toBe(header)
    expect(screen.getByTestId('grid').previousElementSibling).toBe(header)
  })

  it('shows a save line in the slot as a status, also on an empty bench', () => {
    const message: BenchHeaderMessage = {
      text: 'This bench could not be saved on this computer.',
      tone: 'status'
    }
    const { column, header } = renderInColumn(props([], { message }))
    expect(within(header).getByRole('status')).toHaveTextContent(
      'This bench could not be saved on this computer.'
    )
    expect(within(header).queryByRole('alert')).toBeNull()
    expect(column.children).toHaveLength(2)
  })

  it('keeps the slot in place with no message', () => {
    const { header } = renderInColumn(props(onBench))
    const slot = header.querySelector('.bench-header__message')
    expect(slot).not.toBeNull()
    expect(slot).toBeEmptyDOMElement()
  })

  // SOLUSDEV-330 P5B-06 (decision 35): a line with fixed spoken words. The visible line counts
  // every second; a screen reader is told the fixed words once.
  it('draws a line with spoken words hidden from the reader, and one status saying the words', () => {
    const spoken = BENCH_COPY.header.staleSpoken
    const line = (ms: number): BenchHeaderMessage => ({
      text: BENCH_COPY.header.stale(ms),
      spoken,
      tone: 'status'
    })
    const { container, rerender } = render(
      <BenchHeaderBar {...props(onBench, { message: line(12_000) })} />
    )
    const shown = within(container).getByText(BENCH_COPY.header.stale(12_000))
    expect(shown).toHaveAttribute('aria-hidden', 'true')
    expect(shown).not.toHaveAttribute('role')
    expect(shown).toHaveAttribute('title', BENCH_COPY.header.stale(12_000))
    const status = within(container).getByRole('status')
    expect(status).toHaveTextContent(spoken)
    expect(status).toHaveClass('bench-header__spoken')

    rerender(<BenchHeaderBar {...props(onBench, { message: line(13_000) })} />)
    expect(within(container).getByText(BENCH_COPY.header.stale(13_000))).toBeInTheDocument()
    expect(within(container).getAllByRole('status')).toHaveLength(1)
    expect(within(container).getByRole('status')).toHaveTextContent(spoken)
    expect(within(container).getByRole('status')).toBe(status)
  })
})

describe('BenchHeaderBar: a finding handed over to an empty bench', () => {
  it('opens the Findings dialog on it, with + Add still the only button of the header', () => {
    const cited = { ...finding, id: 'f9', headline: 'the battery sags under load' }
    const p = props([])
    const findings = { ...p.findings, openOn: cited.id, openSeq: 1 }
    const { header } = renderInColumn({ ...p, findings })
    const list = within(header).getByRole('dialog', { name: 'Findings' })
    // The bench holds nothing: the finding is read by id, and that read is still out.
    expect(within(list).getByRole('status')).toHaveTextContent(BENCH_COPY.findings.opening)
    expect(getFindingMock).toHaveBeenCalledWith('p1', 'f9')
    expect(within(header).queryByRole('button', { name: /finding/ })).toBeNull()
    expect(within(header).queryByRole('button', { name: 'Record' })).toBeNull()
    expect(within(header).queryByText('Not connected')).toBeNull()
  })

  it('draws no findings chip on an empty bench with nothing handed over', () => {
    const { header } = renderInColumn(props([]))
    expect(header.querySelector('.bench-findings-chip')).toBeNull()
    expect(getFindingMock).not.toHaveBeenCalled()
  })
})

describe('BenchHeaderBar before the part views are known', () => {
  it('draws no picker until the part views are known', () => {
    const p = props(onBench)
    const { header } = renderInColumn({ ...p, picker: { ...p.picker, views: [], loaded: false } })
    expect(within(header).queryByRole('button', { name: 'imu' })).toBeNull()
    expect(header.querySelector('.bench-picker')).toBeNull()
    expect(within(header).queryByText('No longer available')).toBeNull()
    expect(within(header).getByRole('button', { name: 'Record' })).toBeInTheDocument()
  })
})
