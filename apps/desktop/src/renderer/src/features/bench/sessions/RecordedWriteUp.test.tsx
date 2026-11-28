// SOLUSDEV-330 P4-12: what SOL wrote about the session (spec 1.15 V5, 1.10; live-bench.md §11a).
// What happened with `written by SOL` only for a model-made write-up; `SOL is writing this.` while
// it is written; `SOL could not write this.` with `Write it again`; the trimmed line; the
// comparison, What changed and What to try next only when the write-up has them. A line's time is
// the one the server attached, counted from `started_at`; every line is React text.
import { fireEvent, render, screen, within, type RenderResult } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import { BENCH_COPY } from '../benchCopy.constants'
import type { RunWriteUp, WriteUpLine } from '../runs/runsApi'
import {
  RecordedWriteUp,
  RecordedWriteUpBlocks,
  type RecordedWriteUpProps
} from './RecordedWriteUp'

const SPAN = 300_000

function line(
  text: string,
  from_ms: number | null = null,
  to_ms: number | null = null
): WriteUpLine {
  return { text, fact_ids: ['f1'], part_ids: [], finding_id: null, from_ms, to_ms }
}

function writeUp(
  extra: Partial<RunWriteUp> = {},
  blocks: Partial<RunWriteUp['blocks']> = {}
): RunWriteUp {
  const base: RunWriteUp = {
    version: 1,
    state: 'written',
    sol_mode: 'expert',
    generated_at: '2026-11-19T14:10:00Z',
    model_made: false,
    plan_digest: 'a'.repeat(64),
    compared_with: null,
    trimmed: false,
    blocks: {
      what_happened: [line('servo A: 2 signals recorded.')],
      findings: [],
      comparison: null,
      what_changed: null,
      try_next: null
    }
  }
  return { ...base, ...extra, blocks: { ...base.blocks, ...blocks } }
}

interface RwuView extends RenderResult {
  onWriteAgain: ReturnType<typeof vi.fn>
  block: HTMLElement
}

function renderWriteUp(props: Partial<RecordedWriteUpProps> = {}): RwuView {
  const onWriteAgain = vi.fn()
  const view = render(
    <RecordedWriteUp
      writeUp={writeUp()}
      phase="written"
      regenerating={false}
      canWrite
      spanMs={SPAN}
      onWriteAgain={onWriteAgain}
      {...props}
    />
  )
  const block = screen.getByRole('region', { name: BENCH_COPY.session.whatHappened })
  return { ...view, onWriteAgain, block }
}

describe('RecordedWriteUp: What happened', () => {
  it('shows the lines, and written by SOL only when the write-up is model-made', () => {
    const fixed = renderWriteUp()
    expect(within(fixed.block).getByText('servo A: 2 signals recorded.')).toBeInTheDocument()
    expect(within(fixed.block).queryByText(BENCH_COPY.session.writtenBySol)).toBeNull()
    fixed.unmount()

    const made = renderWriteUp({ writeUp: writeUp({ model_made: true }) })
    expect(within(made.block).getByText(BENCH_COPY.session.writtenBySol)).toBeInTheDocument()
  })

  it('says SOL is writing it while it is written, with no line and no button', () => {
    const { block } = renderWriteUp({ writeUp: writeUp({ state: 'writing' }), phase: 'writing' })

    expect(within(block).getByRole('status')).toHaveTextContent(BENCH_COPY.session.writing)
    expect(within(block).queryByRole('listitem')).toBeNull()
    expect(within(block).queryByRole('button')).toBeNull()
  })

  it('says SOL could not write it, and Write it again asks once', () => {
    const { block, onWriteAgain } = renderWriteUp({
      writeUp: writeUp({ state: 'writing' }),
      phase: 'failed'
    })

    expect(within(block).getByText(BENCH_COPY.session.writeFailed)).toBeInTheDocument()
    fireEvent.click(within(block).getByRole('button', { name: BENCH_COPY.session.writeAgain }))
    expect(onWriteAgain).toHaveBeenCalledTimes(1)
  })

  it('holds Write it again while a write is under way', () => {
    const { block } = renderWriteUp({ phase: 'failed', regenerating: true })
    expect(
      within(block).getByRole('button', { name: BENCH_COPY.session.writeAgain })
    ).toBeDisabled()
  })

  it('offers Write it again for a session with no write-up only when it can be written', () => {
    const can = renderWriteUp({ writeUp: null, phase: 'none' })
    expect(
      within(can.block).getByRole('button', { name: BENCH_COPY.session.writeAgain })
    ).toBeVisible()
    can.unmount()

    const cannot = renderWriteUp({ writeUp: null, phase: 'none', canWrite: false })
    expect(within(cannot.block).queryByRole('button')).toBeNull()
  })

  it('offers Write it again under a written write-up of a session, held while writing', () => {
    const written = renderWriteUp()
    expect(within(written.block).getByText('servo A: 2 signals recorded.')).toBeInTheDocument()
    fireEvent.click(
      within(written.block).getByRole('button', { name: BENCH_COPY.session.writeAgain })
    )
    expect(written.onWriteAgain).toHaveBeenCalledTimes(1)
    written.unmount()

    const busy = renderWriteUp({ regenerating: true })
    expect(
      within(busy.block).getByRole('button', { name: BENCH_COPY.session.writeAgain })
    ).toBeDisabled()
  })

  it('offers no Write it again for a run that is not a recorded session', () => {
    for (const phase of ['written', 'failed', 'none'] as const) {
      const { block, unmount } = renderWriteUp({ phase, canWrite: false })
      expect(within(block).queryByRole('button')).toBeNull()
      unmount()
    }
  })

  it('keeps a written write-up’s lines and says SOL could not write it when a rewrite failed', () => {
    const { block } = renderWriteUp({ regenerateFailed: true })

    expect(within(block).getByText('servo A: 2 signals recorded.')).toBeInTheDocument()
    expect(within(block).getByRole('alert')).toHaveTextContent(BENCH_COPY.session.writeFailed)
    expect(within(block).getByRole('button', { name: BENCH_COPY.session.writeAgain })).toBeVisible()
  })
})

describe('RecordedWriteUp: the lines', () => {
  it('says some lines are left out when the write-up was trimmed', () => {
    const { block } = renderWriteUp({ writeUp: writeUp({ trimmed: true }) })
    expect(within(block).getByText(BENCH_COPY.session.trimmed)).toBeInTheDocument()
  })

  it('reads a line’s attached time: from the start, before the recording, onward, none', () => {
    const { block } = renderWriteUp({
      writeUp: writeUp(
        {},
        {
          what_happened: [
            line('one', 134_300, 140_000),
            line('two', -1500, 200),
            line('three', 100_000, SPAN),
            line('four')
          ]
        }
      )
    })
    const items = within(block).getAllByRole('listitem')

    expect(items.map((item) => item.textContent)).toEqual([
      '02:14.3 one',
      `${BENCH_COPY.session.beforeRecording} two`,
      `${BENCH_COPY.session.onward('01:40.0')} three`,
      'four'
    ])
  })

  it('renders model text as text, never as markup', () => {
    const { container } = renderWriteUp({
      writeUp: writeUp({}, { what_happened: [line('<b>servo</b> [x](http://y)')] })
    })

    expect(screen.getByText('<b>servo</b> [x](http://y)')).toBeInTheDocument()
    expect(container.querySelector('b')).toBeNull()
    expect(container.querySelector('a')).toBeNull()
  })
})

describe('RecordedWriteUpBlocks', () => {
  const renderBlocks = (
    value: RunWriteUp | null,
    phase: RecordedWriteUpProps['phase'] = 'written'
  ): RenderResult => render(<RecordedWriteUpBlocks writeUp={value} phase={phase} spanMs={SPAN} />)

  it('shows no comparison, What changed or What to try next on a first session', () => {
    const { container } = renderBlocks(writeUp())

    expect(screen.queryByText(BENCH_COPY.session.onlyBecause)).toBeNull()
    expect(screen.queryByText(BENCH_COPY.session.whatChanged)).toBeNull()
    expect(screen.queryByText(BENCH_COPY.session.tryNext)).toBeNull()
    expect(container).toBeEmptyDOMElement()
  })

  it('shows the comparison under its heading, and What changed behind Show what changed', () => {
    renderBlocks(
      writeUp(
        { compared_with: 'run-0' },
        {
          comparison: [line('Compared with pick: 1 new, 0 cleared, 0 persisting findings.')],
          what_changed: [line('config_version of servo A changed.')]
        }
      )
    )
    const comparison = screen.getByRole('region', { name: BENCH_COPY.session.onlyBecause })
    expect(within(comparison).getByText(BENCH_COPY.session.onlyBecause)).toBeInTheDocument()
    expect(within(comparison).getByText(/Compared with pick/)).toBeInTheDocument()

    const changed = screen.getByRole('region', { name: BENCH_COPY.session.whatChanged })
    const show = within(changed).getByRole('button', { name: BENCH_COPY.session.showWhatChanged })
    expect(show).toHaveAttribute('aria-expanded', 'false')
    expect(within(changed).queryByText('config_version of servo A changed.')).toBeNull()
    fireEvent.click(show)
    expect(show).toHaveAttribute('aria-expanded', 'true')
    expect(within(changed).getByText('config_version of servo A changed.')).toBeInTheDocument()
  })

  it('shows What to try next when the write-up has it', () => {
    renderBlocks(writeUp({}, { try_next: [line('stall: a possible cause is load: 1.6 A.')] }))
    const next = screen.getByRole('region', { name: BENCH_COPY.session.tryNext })
    expect(within(next).getByText('stall: a possible cause is load: 1.6 A.')).toBeInTheDocument()
  })

  it('shows nothing while the write-up is being written or has none', () => {
    const blocks = { comparison: [line('x')], try_next: [line('y')] }
    const writing = renderBlocks(writeUp({ state: 'writing' }, blocks), 'writing')
    expect(writing.container).toBeEmptyDOMElement()
    writing.unmount()
    expect(renderBlocks(null, 'none').container).toBeEmptyDOMElement()
  })

  it('leaves out an empty block', () => {
    const { container } = renderBlocks(writeUp({}, { comparison: [], try_next: [] }))
    expect(container).toBeEmptyDOMElement()
  })
})
