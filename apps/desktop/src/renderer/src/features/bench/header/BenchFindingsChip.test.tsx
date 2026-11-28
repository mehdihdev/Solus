// SOLUSDEV-330 P2-18: the header's findings chip (live-bench.md §3, §10): the count, the list as
// a dialog of finding cards each with its tag, the shell's hand-off and the jump from a tag.
import { act, fireEvent, render, screen, within } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { getFinding, type Finding } from '../../../lib/api/findings'
import { BENCH_COPY } from '../benchCopy.constants'
import { useBenchFindingFocusStore } from '../findings/benchFindingFocusStore'
import { BenchFindingsChip, type BenchFindingsChipProps } from './BenchFindingsChip'

// The one read the chip can start: a handed-over finding its own list does not hold, by id.
vi.mock('../../../lib/api/findings', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../../lib/api/findings')>()),
  getFinding: vi.fn()
}))
const getFindingMock = vi.mocked(getFinding)

vi.mock('../findings/FindingCard', () => ({
  FindingCard: ({
    finding,
    surface,
    defaultOpen
  }: {
    finding: Finding
    surface?: string
    defaultOpen?: boolean
  }) => (
    <article
      data-testid="finding-card"
      data-surface={surface}
      data-open={defaultOpen ? 'true' : 'false'}
    >
      {finding.headline}
    </article>
  )
}))

const finding = (id: string, headline: string): Finding => ({
  id,
  rule_id: 'current_over_rating',
  severity: 'warning',
  source: 'observer',
  status: 'open',
  headline,
  explanation: '',
  detail: null,
  subjects: ['elbow'],
  evidence: {},
  count: 1,
  first_seen: '2026-11-18T10:00:00Z',
  last_seen: '2026-11-18T10:00:00Z',
  matrix_cell: null,
  domain: null,
  dismissed_until: null,
  created_at: '2026-11-18T10:00:00Z',
  updated_at: '2026-11-18T10:00:00Z'
})

const three = [
  finding('f1', 'elbow draws 1.6 A against a 1.2 A rating'),
  finding('f2', 'imu stream gap'),
  finding('f3', 'wrist position over its limit')
]

beforeEach(() => {
  vi.clearAllMocks()
  getFindingMock.mockRejectedValue(new Error('not asked for in this test'))
  act(() => {
    useBenchFindingFocusStore.getState().resetScope()
    useBenchFindingFocusStore.getState().setFindings(three.map((f, i) => ({ id: f.id, at: i })))
  })
})

type ChipExtra = Partial<Omit<BenchFindingsChipProps, 'projectId' | 'findings'>>

const chip = (findings: Finding[], extra: ChipExtra = {}): React.JSX.Element => (
  <BenchFindingsChip
    projectId="p1"
    findings={findings}
    onJump={vi.fn()}
    onChanged={vi.fn()}
    {...extra}
  />
)

function renderChip(findings: Finding[], extra: ChipExtra = {}): ReturnType<typeof render> {
  return render(chip(findings, extra))
}

const cardsOf = (list: HTMLElement): [string | null, string | null][] =>
  within(list)
    .getAllByTestId('finding-card')
    .map((card) => [card.textContent, card.getAttribute('data-open')])

describe('BenchFindingsChip', () => {
  it('reads 1 finding and 3 findings', () => {
    const { unmount } = renderChip(three.slice(0, 1))
    expect(screen.getByRole('button', { name: '1 finding' })).toBeInTheDocument()
    unmount()
    renderChip(three)
    expect(screen.getByRole('button', { name: '3 findings' })).toBeInTheDocument()
  })

  it('is hidden with no finding', () => {
    const { container } = renderChip([])
    expect(container).toBeEmptyDOMElement()
  })

  it('opens a dialog named Findings with a bench card per finding, its tag before it', () => {
    renderChip(three)
    const chip = screen.getByRole('button', { name: '3 findings' })
    fireEvent.click(chip)
    expect(chip).toHaveAttribute('aria-expanded', 'true')
    const list = screen.getByRole('dialog', { name: 'Findings' })
    const cards = within(list).getAllByTestId('finding-card')
    expect(cards).toHaveLength(3)
    cards.forEach((card) => expect(card).toHaveAttribute('data-surface', 'bench'))
    const rows = within(list).getAllByRole('listitem')
    const tag = within(rows[1]).getByRole('button', { name: 'Finding F2' })
    expect(tag.compareDocumentPosition(cards[1]) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    expect(cards[1]).toHaveTextContent('imu stream gap')
  })

  it("opens on the shell's hand-off with that card expanded", () => {
    const { rerender } = renderChip(three)
    expect(screen.queryByRole('dialog')).toBeNull()
    rerender(
      <BenchFindingsChip
        projectId="p1"
        findings={three}
        openOn="f3"
        onJump={vi.fn()}
        onChanged={vi.fn()}
      />
    )
    const cards = within(screen.getByRole('dialog', { name: 'Findings' })).getAllByTestId(
      'finding-card'
    )
    expect(cards.map((card) => card.getAttribute('data-open'))).toEqual(['false', 'false', 'true'])
  })

  it('opens on a hand-off given at mount', () => {
    renderChip(three, { openOn: 'f1' })
    const [first] = within(screen.getByRole('dialog', { name: 'Findings' })).getAllByTestId(
      'finding-card'
    )
    expect(first).toHaveAttribute('data-open', 'true')
  })

  it('closes on Escape and gives the focus back to the chip', () => {
    renderChip(three)
    const chip = screen.getByRole('button', { name: '3 findings' })
    chip.focus()
    fireEvent.click(chip)
    const list = screen.getByRole('dialog', { name: 'Findings' })
    fireEvent.keyDown(within(list).getAllByRole('button')[0], { key: 'Escape' })
    expect(screen.queryByRole('dialog')).toBeNull()
    expect(chip).toHaveFocus()
  })

  it('closes the list and jumps when a tag is clicked', () => {
    const onJump = vi.fn()
    renderChip(three, { onJump })
    fireEvent.click(screen.getByRole('button', { name: '3 findings' }))
    const list = screen.getByRole('dialog', { name: 'Findings' })
    fireEvent.click(within(list).getByRole('button', { name: 'Finding F3' }))
    expect(screen.queryByRole('dialog')).toBeNull()
    expect(onJump).toHaveBeenCalledWith('f3')
  })
})

describe('BenchFindingsChip: the hand-off from a SOL citation', () => {
  const CITED = finding('f9', 'the battery sags under load')

  it('opens again when the same finding is handed over a second time', () => {
    const { rerender } = renderChip(three, { openOn: 'f1', openSeq: 1 })
    const list = screen.getByRole('dialog', { name: 'Findings' })
    fireEvent.keyDown(within(list).getAllByRole('button')[0], { key: 'Escape' })
    expect(screen.queryByRole('dialog')).toBeNull()

    rerender(chip(three, { openOn: 'f1', openSeq: 2 }))
    const again = screen.getByRole('dialog', { name: 'Findings' })
    expect(cardsOf(again).map(([, open]) => open)).toEqual(['true', 'false', 'false'])
  })

  it('does not open again when nothing new was handed over', () => {
    const { rerender } = renderChip(three, { openOn: 'f1', openSeq: 1 })
    fireEvent.keyDown(screen.getByRole('dialog'), { key: 'Escape' })
    rerender(chip(three.slice(0, 2), { openOn: 'f1', openSeq: 1 }))
    expect(screen.queryByRole('dialog')).toBeNull()
  })

  it('reads a cited finding the bench does not hold by id, on a bench with no finding', async () => {
    getFindingMock.mockResolvedValue(CITED)
    renderChip([], { openOn: 'f9', openSeq: 1 })
    const list = await screen.findByRole('dialog', { name: 'Findings' })
    expect(await within(list).findByTestId('finding-card')).toHaveTextContent(CITED.headline)
    expect(cardsOf(list)).toEqual([[CITED.headline, 'true']])
    expect(within(list).getByTestId('finding-card')).toHaveAttribute('data-surface', 'bench')
    expect(getFindingMock).toHaveBeenCalledWith('p1', 'f9')
    // No finding of the bench's own: no count is claimed.
    expect(screen.queryByRole('button', { name: /finding/ })).toBeNull()
  })

  it('shows the cited finding first and expanded, beside the bench’s own, folded', async () => {
    getFindingMock.mockResolvedValue(CITED)
    renderChip(three.slice(0, 2), { openOn: 'f9', openSeq: 1 })
    const list = screen.getByRole('dialog', { name: 'Findings' })
    await within(list).findByText(CITED.headline)
    expect(cardsOf(list)).toEqual([
      [CITED.headline, 'true'],
      [three[0].headline, 'false'],
      [three[1].headline, 'false']
    ])
    expect(screen.getByRole('button', { name: '2 findings' })).toBeInTheDocument()
  })

  it('says so while the cited finding is read, and when it cannot be read', async () => {
    let fail: (reason: Error) => void = () => undefined
    getFindingMock.mockReturnValue(new Promise<Finding>((_resolve, reject) => (fail = reject)))
    renderChip([], { openOn: 'f9', openSeq: 1 })
    const list = screen.getByRole('dialog', { name: 'Findings' })
    expect(within(list).getByRole('status')).toHaveTextContent(BENCH_COPY.findings.opening)

    await act(async () => fail(new Error('404')))
    expect(within(list).getByRole('alert')).toHaveTextContent(BENCH_COPY.findings.notFound)
    expect(within(list).queryByTestId('finding-card')).toBeNull()
  })
})

describe('BenchFindingsChip: a cited finding and the bench’s own list', () => {
  const CITED = finding('f9', 'the battery sags under load')

  it('reads by id once the bench’s own list has been loading for 3 s, and shows the card', async () => {
    vi.useFakeTimers()
    try {
      getFindingMock.mockResolvedValue(CITED)
      renderChip([], { openOn: 'f9', openSeq: 1, status: 'loading' })
      const list = screen.getByRole('dialog', { name: 'Findings' })
      await act(async () => {
        await vi.advanceTimersByTimeAsync(2_900)
      })
      expect(getFindingMock).not.toHaveBeenCalled()
      expect(within(list).getByRole('status')).toHaveTextContent(BENCH_COPY.findings.opening)

      await act(async () => {
        await vi.advanceTimersByTimeAsync(200)
      })
      expect(getFindingMock).toHaveBeenCalledWith('p1', 'f9')
      expect(cardsOf(list)).toEqual([[CITED.headline, 'true']])
    } finally {
      vi.useRealTimers()
    }
  })

  it('reads nothing by id for a finding the bench already holds', () => {
    renderChip(three, { openOn: 'f2', openSeq: 1 })
    expect(screen.getByRole('dialog', { name: 'Findings' })).toBeInTheDocument()
    expect(getFindingMock).not.toHaveBeenCalled()
  })

  it('lists only the bench’s own findings when the chip itself is pressed afterwards', async () => {
    getFindingMock.mockResolvedValue(CITED)
    renderChip(three.slice(0, 1), { openOn: 'f9', openSeq: 1 })
    await screen.findByText(CITED.headline)
    const button = screen.getByRole('button', { name: '1 finding' })
    fireEvent.click(button)
    expect(screen.queryByRole('dialog')).toBeNull()
    fireEvent.click(button)
    expect(cardsOf(screen.getByRole('dialog'))).toEqual([[three[0].headline, 'false']])
  })
})

describe('BenchFindingsChip: a findings read that failed', () => {
  it('says the findings are unavailable, with Retry, instead of drawing nothing', () => {
    const onChanged = vi.fn()
    const { container } = renderChip([], { status: 'unavailable', onChanged })
    expect(container).not.toBeEmptyDOMElement()
    expect(screen.getByRole('alert')).toHaveTextContent(BENCH_COPY.findings.unavailable)
    fireEvent.click(screen.getByRole('button', { name: BENCH_COPY.header.retry }))
    expect(onChanged).toHaveBeenCalledOnce()
  })

  it('keeps the count of what was read beside the line', () => {
    renderChip(three.slice(0, 1), { status: 'unavailable' })
    expect(screen.getByRole('button', { name: '1 finding' })).toBeInTheDocument()
    expect(screen.getByRole('alert')).toHaveTextContent(BENCH_COPY.findings.unavailable)
  })

  it('says nothing of the kind while the read is pending or ready', () => {
    const { container, rerender } = renderChip([], { status: 'loading' })
    expect(container).toBeEmptyDOMElement()
    rerender(chip([], { status: 'ready' }))
    expect(container).toBeEmptyDOMElement()
  })
})

describe('BenchFindingsChip: a tag jump asked from outside the bench', () => {
  it('closes the open list', () => {
    renderChip(three)
    fireEvent.click(screen.getByRole('button', { name: '3 findings' }))
    expect(screen.getByRole('dialog')).toBeInTheDocument()
    act(() => useBenchFindingFocusStore.getState().requestJump('f2'))
    expect(screen.queryByRole('dialog')).toBeNull()
  })

  it('does not close a list opened after an earlier jump', () => {
    act(() => useBenchFindingFocusStore.getState().requestJump('f2'))
    renderChip(three, { openOn: 'f1', openSeq: 1 })
    expect(screen.getByRole('dialog')).toBeInTheDocument()
  })
})

// P11-A item 10: the list reads in tag order, whatever order the read gave (F10 after F9).
describe('BenchFindingsChip: the list order', () => {
  it('lists the findings in tag order, whatever order they were read in', () => {
    const many = Array.from({ length: 10 }, (_, i) => finding(`g${i + 1}`, `finding ${i + 1}`))
    act(() => {
      useBenchFindingFocusStore.getState().resetScope()
      useBenchFindingFocusStore.getState().setFindings(many.map((f, i) => ({ id: f.id, at: i })))
    })
    renderChip([many[9], many[1], many[0], many[8]])
    fireEvent.click(screen.getByRole('button', { name: '4 findings' }))
    const list = screen.getByRole('dialog', { name: 'Findings' })
    expect(
      within(list)
        .getAllByRole('button', { name: /^Finding F/ })
        .map((tag) => tag.textContent)
    ).toEqual(['F1', 'F2', 'F9', 'F10'])
  })
})
