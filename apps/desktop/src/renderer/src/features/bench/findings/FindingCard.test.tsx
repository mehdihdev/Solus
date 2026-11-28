// SOLUSDEV-321 P2-T7 — one finding: headline, the narration as TEXT (never markup), and on
// click the latest evidence (top-level keys, latest-wins — never `items[-1]`), the ranked causes
// and the code site; Resolve offers the code site as the fix only when the person ticks it.
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import type { Finding } from '../../../lib/api/findings'
import { useSettingsStore } from '../../../store/settingsStore'
import { BENCH_COPY } from '../benchCopy.constants'
import * as lookApi from '../looks/lookApi'
import * as actions from './findingActions'
import { FindingCard } from './FindingCard'

vi.mock('../looks/lookApi', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../looks/lookApi')>()),
  getLookNote: vi.fn(),
  fetchLookStill: vi.fn()
}))

vi.mock('./findingActions', async (importOriginal) => ({
  ...(await importOriginal<typeof import('./findingActions')>()),
  explainFinding: vi.fn(),
  proposeFindingFix: vi.fn(),
  openFindingCodeSite: vi.fn(),
  fileFinding: vi.fn(),
  dismissBenchFinding: vi.fn(),
  resolveBenchFinding: vi.fn()
}))

const CODE = '3f1c2b4a-5d6e-4f70-8a9b-0c1d2e3f4a5b'
const SOURCE = '7a8b9c0d-1e2f-4a3b-8c4d-5e6f7a8b9c0d'
const HOSTILE_EXPLANATION = '<img src=x onerror="alert(1)">The rail sagged <b>with</b> the stall.'
const DETAIL =
  'suggested headline: <script>steal()</script> servo 3 stalled\nnot grounded: It drew 9 A.'

const finding = (over: Partial<Finding> = {}): Finding => ({
  id: 'f1',
  rule_id: 'tracking_error_stall',
  severity: 'critical',
  source: 'observer',
  status: 'open',
  headline: 'servo 3 (joint 3) stalls at 12.0 deg against a 40.0 deg command',
  explanation: HOSTILE_EXPLANATION,
  detail: DETAIL,
  causes_ranked: ['power_supply', 'mechanical_load'],
  subjects: ['e1'],
  evidence: {
    current_a: 2.4,
    bounds_source: 'config',
    unit: 'deg',
    robot_id: 'r1',
    session_id: 's1',
    also: ['current_over_rating'],
    code_site: { entity_id: CODE, source_id: SOURCE, path: 'fw/fake_arm.ino', line: 13 },
    causes: [
      { kind: 'mechanical_load', for: ['position held 1.2 s'], against: [] },
      { kind: 'power_supply', for: ['rail sagged at the peak'], against: ['no brownout reset'] }
    ],
    items: [{ current_a: 9.9 }]
  },
  count: 4,
  first_seen: '2026-10-27T10:00:05+00:00',
  last_seen: '2026-10-27T10:00:09+00:00',
  matrix_cell: null,
  domain: 'electrical',
  dismissed_until: null,
  created_at: '',
  updated_at: '',
  ...over
})

beforeEach(() => {
  vi.clearAllMocks()
  useSettingsStore.setState({ solMode: 'Guide' })
})

describe('FindingCard', () => {
  it('explanation renders as text', () => {
    const { container } = render(
      <FindingCard projectId="p1" finding={finding()} onChanged={vi.fn()} />
    )
    expect(screen.getByText(HOSTILE_EXPLANATION)).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: /servo 3 \(joint 3\) stalls/ }))
    // `detail` is lines of text: each line is its own text node, nothing is parsed into markup.
    expect(
      screen.getByText('suggested headline: <script>steal()</script> servo 3 stalled')
    ).toBeInTheDocument()
    expect(screen.getByText('not grounded: It drew 9 A.')).toBeInTheDocument()
    expect(container.querySelector('img, script, b')).toBeNull()
  })

  it('keeps the explanation behind the click in Expert mode', () => {
    useSettingsStore.setState({ solMode: 'Expert' })
    render(<FindingCard projectId="p1" finding={finding()} onChanged={vi.fn()} />)
    expect(screen.queryByText(HOSTILE_EXPLANATION)).not.toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: /servo 3 \(joint 3\) stalls/ }))
    expect(screen.getByText(HOSTILE_EXPLANATION)).toBeInTheDocument()
  })

  it('shows the latest evidence, the ranked causes and the code site on click', () => {
    render(<FindingCard projectId="p1" finding={finding()} onChanged={vi.fn()} />)
    expect(screen.queryByText('fw/fake_arm.ino:13')).not.toBeInTheDocument()
    expect(screen.getByText(/×4/)).toBeInTheDocument()
    expect(screen.getByText(/last seen/).querySelector('time')).toHaveAttribute(
      'datetime',
      '2026-10-27T10:00:09+00:00'
    )
    fireEvent.click(screen.getByRole('button', { name: /servo 3 \(joint 3\) stalls/ }))
    const evidence = screen.getByRole('list', { name: 'Evidence' })
    expect(within(evidence).getByText('current a')).toBeInTheDocument()
    expect(within(evidence).getByText('2.4')).toBeInTheDocument()
    expect(within(evidence).queryByText('9.9')).not.toBeInTheDocument()
    expect(within(evidence).queryByText('robot id')).not.toBeInTheDocument()
    const causes = within(screen.getByRole('list', { name: 'Likely causes' })).getAllByRole(
      'listitem'
    )
    expect(causes.map((item) => item.textContent)).toEqual([
      expect.stringMatching(/^power supply.*rail sagged at the peak.*no brownout reset/),
      expect.stringMatching(/^mechanical load.*position held 1\.2 s/)
    ])
    expect(screen.getByText('fw/fake_arm.ino:13')).toBeInTheDocument()
    expect(screen.getByText(/current_over_rating/)).toBeInTheDocument()
  })

  it('opens already expanded when a marker opened it', () => {
    render(<FindingCard projectId="p1" finding={finding()} defaultOpen onChanged={vi.fn()} />)
    expect(screen.getByRole('list', { name: 'Evidence' })).toBeInTheDocument()
  })
})

describe('FindingCard resolve', () => {
  it('Resolve with note sends the code site as the fix only when ticked', async () => {
    const onChanged = vi.fn()
    vi.mocked(actions.resolveBenchFinding).mockResolvedValue(finding({ status: 'resolved' }))
    render(<FindingCard projectId="p1" finding={finding()} onChanged={onChanged} />)
    fireEvent.click(screen.getByRole('button', { name: 'Resolve with note' }))
    const submit = screen.getByRole('button', { name: 'Resolve' })
    expect(submit).toBeDisabled()
    fireEvent.change(screen.getByLabelText('Resolution note'), {
      target: { value: 'Replaced the cracked horn' }
    })
    fireEvent.click(screen.getByRole('checkbox', { name: 'Fixed in fw/fake_arm.ino:13' }))
    fireEvent.click(submit)
    await waitFor(() =>
      expect(actions.resolveBenchFinding).toHaveBeenCalledExactlyOnceWith(
        'p1',
        expect.objectContaining({ id: 'f1' }),
        'Replaced the cracked horn',
        CODE
      )
    )
    await waitFor(() => expect(onChanged).toHaveBeenCalledOnce())
  })

  it('offers no fix box and no Open the tool without a usable code site', () => {
    render(
      <FindingCard
        projectId="p1"
        finding={finding({ evidence: { current_a: 2.4 } })}
        onChanged={vi.fn()}
      />
    )
    expect(screen.queryByRole('button', { name: 'Open the tool' })).not.toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Resolve with note' }))
    expect(screen.queryByRole('checkbox')).not.toBeInTheDocument()
  })
})

// SOLUSDEV-330 P7-18: a look's finding carries the look's strip; its id keys stay out of the
// generic evidence list. Every other finding is unchanged.
describe('FindingCard for a look', () => {
  const LOOK_EVIDENCE = {
    look_id: 'l1',
    camera_id: 'c1',
    still_ids: ['a1'],
    note_id: 'n1',
    trigger: 'finding',
    window_start: '2026-11-22T10:00:04Z'
  }
  const lookFinding = finding({
    rule_id: 'sol_look',
    severity: 'warning',
    source: 'sol',
    headline: 'SOL’s look found something to check',
    explanation: '',
    detail: null,
    evidence: LOOK_EVIDENCE
  })

  beforeEach(() => {
    vi.mocked(lookApi.getLookNote).mockResolvedValue({
      findingId: 'f1',
      lookId: 'l1',
      cameraId: 'c1',
      trigger: 'finding',
      at: '2026-11-22T10:00:05Z',
      sees: 'The gripper is open.',
      what: 'Check the gripper servo.',
      stills: []
    })
  })

  it('shows the label and the strip and leaves the look ids out of the evidence', async () => {
    render(<FindingCard projectId="p1" finding={lookFinding} defaultOpen onChanged={vi.fn()} />)
    expect(screen.getByText(BENCH_COPY.look.finding.label)).toBeInTheDocument()
    expect(await screen.findByText('The gripper is open.')).toBeInTheDocument()
    expect(lookApi.getLookNote).toHaveBeenCalledExactlyOnceWith('p1', 'f1')
    const evidence = screen.getByRole('list', { name: 'Evidence' })
    for (const key of ['look id', 'camera id', 'still ids', 'note id']) {
      expect(within(evidence).queryByText(key)).not.toBeInTheDocument()
    }
    expect(within(evidence).queryByText('l1')).not.toBeInTheDocument()
    expect(within(evidence).getByText('trigger')).toBeInTheDocument()
    expect(within(evidence).getByText('window start')).toBeInTheDocument()
  })

  it('any other finding has no strip and keeps every evidence key', () => {
    const other = finding({ evidence: { look_id: 'l1', note_id: 'n1', current_a: 2.4 } })
    render(<FindingCard projectId="p1" finding={other} defaultOpen onChanged={vi.fn()} />)
    expect(screen.queryByText(BENCH_COPY.look.finding.label)).not.toBeInTheDocument()
    expect(lookApi.getLookNote).not.toHaveBeenCalled()
    const evidence = screen.getByRole('list', { name: 'Evidence' })
    expect(within(evidence).getByText('look id')).toBeInTheDocument()
    expect(within(evidence).getByText('note id')).toBeInTheDocument()
    expect(within(evidence).getByText('current a')).toBeInTheDocument()
  })
})

// SOLUSDEV-330 P2: on the bench the card's two SOL actions are the bench's turns.
describe('FindingCard asking SOL', () => {
  const ask = async (label: string): Promise<void> => {
    fireEvent.click(screen.getByRole('button', { name: label }))
    await waitFor(() => expect(screen.getByRole('button', { name: label })).toBeEnabled())
  }

  beforeEach(() => {
    vi.mocked(actions.explainFinding).mockResolvedValue(true)
    vi.mocked(actions.proposeFindingFix).mockResolvedValue(true)
  })

  it('on the bench passes the bench surface to Explain more and Propose a fix', async () => {
    render(<FindingCard projectId="p1" finding={finding()} surface="bench" onChanged={vi.fn()} />)
    await ask('Explain more')
    await ask('Propose a fix')
    const asked = expect.objectContaining({ id: 'f1' })
    expect(actions.explainFinding).toHaveBeenCalledExactlyOnceWith('p1', asked, 'bench')
    expect(actions.proposeFindingFix).toHaveBeenCalledExactlyOnceWith('p1', asked, 'bench')
  })

  it('on the bench says the answer is in the sidebar, where the bench turn runs', async () => {
    render(<FindingCard projectId="p1" finding={finding()} surface="bench" onChanged={vi.fn()} />)
    await ask('Explain more')
    expect(screen.getByText('SOL answered in the sidebar.')).toBeInTheDocument()
    expect(screen.queryByText(/SOL window/)).not.toBeInTheDocument()
    vi.mocked(actions.proposeFindingFix).mockResolvedValue(false)
    await ask('Propose a fix')
    expect(screen.getByText('SOL could not take this now — see the sidebar.')).toBeInTheDocument()
  })

  it('with no surface says the answer is in the SOL window', async () => {
    render(<FindingCard projectId="p1" finding={finding()} onChanged={vi.fn()} />)
    await ask('Explain more')
    expect(screen.getByText('SOL answered in the SOL window.')).toBeInTheDocument()
  })

  it('with no surface passes none', async () => {
    render(<FindingCard projectId="p1" finding={finding()} onChanged={vi.fn()} />)
    await ask('Explain more')
    await ask('Propose a fix')
    expect(vi.mocked(actions.explainFinding).mock.calls).toHaveLength(1)
    expect(vi.mocked(actions.explainFinding).mock.calls[0]?.[2]).toBeUndefined()
    expect(vi.mocked(actions.proposeFindingFix).mock.calls).toHaveLength(1)
    expect(vi.mocked(actions.proposeFindingFix).mock.calls[0]?.[2]).toBeUndefined()
  })
})
