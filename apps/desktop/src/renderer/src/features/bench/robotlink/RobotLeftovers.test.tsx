// SOLUSDEV-330 P10-25: a recording a crash left on a robot computer (spec 1.12 "Leftovers", 1.13
// R1 R2 R4, 1.19; decision 41, 10.7 "Caps, never auto-delete"). The person's own are named with
// Pull and Delete; Delete asks inline first (no browser dialog) and Keep calls nothing; the rest
// are counted as the server counted them; a teammate's 404 shows nothing. Nothing is pulled or
// deleted by itself.
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { ApiError } from '../../../lib/api/envelope.types'
import type { SessionLink } from '../benchScreen.types'
import type { BenchLinkRow } from '../data/benchLinkRows'
import {
  deleteRobotRecording,
  listRobotRecordings,
  pullRobotRecording,
  cancelRobotPull
} from './robotLinkApi'
import { ROBOT_LINK_COPY } from './robotLinkCopy.constants'
import type { RobotRecording, RobotRecordings } from './robotLinkWire'
import { RobotLeftovers } from './RobotLeftovers'
import { robotRecordingDate } from './useRobotRecordings'

vi.mock('./robotLinkApi', () => ({
  cancelRobotPull: vi.fn(),
  pullRobotRecording: vi.fn(),
  listRobotRecordings: vi.fn(),
  deleteRobotRecording: vi.fn()
}))

const ORIN = '11111111-1111-4111-8111-111111111111'
const RUN = '33333333-3333-4333-8333-333333333333'
const RUN_B = '44444444-4444-4444-8444-444444444444'
const MIB = 1024 * 1024
const STARTED = '2026-11-22T09:00:00Z'

const link = (extra: Partial<SessionLink> = {}): SessionLink => ({
  source: 'ssh:SHA256:orin',
  device_ref: 'ssh:SHA256:orin',
  label: 'Jetson Orin',
  carrier: 'udp',
  status: 'connected',
  rate_hz: 200,
  packets: 10,
  dropped: 0,
  lost_pct: 0,
  last_at: '2026-11-23T10:00:00Z',
  resolved: true,
  brain_id: ORIN,
  delay_ms: null,
  resets: 0,
  wraps: 0,
  clock: null,
  ...extra
})
const rows = (extra: Partial<SessionLink> = {}): BenchLinkRow[] => [
  { sessionId: 's1', mine: true, link: link(extra) }
]

const leftover = (extra: Partial<RobotRecording> = {}): RobotRecording => ({
  brain_id: ORIN,
  run_id: RUN,
  started_at: STARTED,
  bytes: 340 * MIB,
  segments: 12,
  complete: true,
  state: 'left',
  ...extra
})
const answer = (extra: Partial<RobotRecordings> = {}): RobotRecordings => ({
  recordings: [leftover()],
  others: 0,
  others_bytes: 0,
  ...extra
})

const listMock = vi.mocked(listRobotRecordings)
const pullMock = vi.mocked(pullRobotRecording)
const deleteMock = vi.mocked(deleteRobotRecording)
const date = robotRecordingDate(STARTED)
const LINE = ROBOT_LINK_COPY.leftovers.line(date, 'Jetson Orin', '340')
const CONFIRM = ROBOT_LINK_COPY.leftovers.confirm(date, 'Jetson Orin', '340')

async function drawn(read: RobotRecordings, links = rows()): Promise<HTMLElement> {
  listMock.mockResolvedValue(read)
  const { container } = render(<RobotLeftovers projectId="p" rows={links} />)
  await waitFor(() => expect(listMock).toHaveBeenCalled())
  return container
}

const confirmSpy = vi.fn(() => true)

beforeEach(() => {
  vi.clearAllMocks()
  vi.stubGlobal('confirm', confirmSpy)
})
afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
})

describe('RobotLeftovers: the list', () => {
  it("names the person's own leftover with Pull and Delete, and acts on nothing by itself", async () => {
    await drawn(answer())
    const line = await screen.findByText(LINE)
    expect(LINE).toBe(`A recording from ${date} is still on Jetson Orin (340 MB)`)
    const item = line.closest('li') as HTMLElement
    expect(within(item).getByRole('button', { name: ROBOT_LINK_COPY.leftovers.pull })).toBeEnabled()
    expect(
      within(item).getByRole('button', { name: ROBOT_LINK_COPY.leftovers.delete })
    ).toBeEnabled()
    expect(listMock.mock.calls.map((call) => call.slice(0, 2))).toEqual([['p', 's1']])
    expect(pullMock).not.toHaveBeenCalled()
    expect(deleteMock).not.toHaveBeenCalled()
    expect(vi.mocked(cancelRobotPull)).not.toHaveBeenCalled()
  })

  it('counts the others as the server counted them, on the session computer', async () => {
    await drawn(answer({ recordings: [], others: 2, others_bytes: 50 * MIB }))
    expect(
      await screen.findByText(ROBOT_LINK_COPY.leftovers.others(2, '50', 'Jetson Orin'))
    ).toBeInTheDocument()
    expect(screen.queryByRole('button')).toBeNull()
  })

  it('counts one other recording in the singular', async () => {
    await drawn(answer({ recordings: [], others: 1, others_bytes: 12 * MIB }))
    expect(
      await screen.findByText('1 other recording uses 12 MB on Jetson Orin.')
    ).toBeInTheDocument()
  })

  it('draws no others line when the server counted none', async () => {
    const container = await drawn(answer())
    await screen.findByText(LINE)
    expect(container.textContent).not.toMatch(/other recordings/)
  })

  it('shows nothing for a 404 from R1 (a teammate)', async () => {
    listMock.mockRejectedValue(new ApiError(404, 'not_found', 'Not found.'))
    const { container } = render(<RobotLeftovers projectId="p" rows={rows()} />)
    await waitFor(() => expect(listMock).toHaveBeenCalledTimes(1))
    await Promise.resolve()
    expect(container).toBeEmptyDOMElement()
  })

  it('asks nothing for a bench with no connected robot computer', () => {
    const { container } = render(
      <RobotLeftovers projectId="p" rows={rows({ status: 'unreachable' })} />
    )
    expect(listMock).not.toHaveBeenCalled()
    expect(container).toBeEmptyDOMElement()
  })

  it('draws a leftover being pulled without Pull or Delete', async () => {
    await drawn(answer({ recordings: [leftover({ state: 'pulling' })] }))
    await screen.findByText(LINE)
    expect(screen.queryByRole('button')).toBeNull()
  })

  it("draws a computer's name as text, never as markup", async () => {
    await drawn(answer(), rows({ label: '<b>orin</b>' }))
    expect(
      await screen.findByText(ROBOT_LINK_COPY.leftovers.line(date, '<b>orin</b>', '340'))
    ).toBeInTheDocument()
    expect(document.querySelector('b')).toBeNull()
  })
})

describe('RobotLeftovers: Pull', () => {
  it('calls R2 once on Pull, then reads R1 again', async () => {
    pullMock.mockResolvedValue('waiting')
    await drawn(answer())
    fireEvent.click(await screen.findByRole('button', { name: ROBOT_LINK_COPY.leftovers.pull }))
    await waitFor(() => expect(listMock).toHaveBeenCalledTimes(2))
    expect(pullMock).toHaveBeenCalledTimes(1)
    expect(pullMock).toHaveBeenCalledWith('p', RUN)
    expect(deleteMock).not.toHaveBeenCalled()
  })

  it("shows the server's refusal of a pull", async () => {
    pullMock.mockRejectedValue(new ApiError(409, 'pull_in_flight', 'A pull is already running.'))
    await drawn(answer())
    fireEvent.click(await screen.findByRole('button', { name: ROBOT_LINK_COPY.leftovers.pull }))
    expect(await screen.findByRole('alert')).toHaveTextContent('A pull is already running.')
    expect(listMock).toHaveBeenCalledTimes(1)
  })
})

describe('RobotLeftovers: Delete asks inline first', () => {
  it('asks with the concrete action before R4, and Delete then calls R4 once', async () => {
    deleteMock.mockResolvedValue(12)
    await drawn(answer({ recordings: [leftover(), leftover({ run_id: RUN_B, bytes: 5 * MIB })] }))
    const item = (await screen.findByText(LINE)).closest('li') as HTMLElement
    fireEvent.click(within(item).getByRole('button', { name: ROBOT_LINK_COPY.leftovers.delete }))
    expect(deleteMock).not.toHaveBeenCalled()
    expect(confirmSpy).not.toHaveBeenCalled()
    expect(CONFIRM).toBe(
      `Delete the recording from ${date} on Jetson Orin (340 MB)? It cannot be undone.`
    )
    const ask = screen.getByText(CONFIRM).closest('[role="group"]') as HTMLElement
    expect(within(ask).getByRole('button', { name: ROBOT_LINK_COPY.leftovers.keep })).toBeEnabled()
    fireEvent.click(within(ask).getByRole('button', { name: ROBOT_LINK_COPY.leftovers.delete }))
    await waitFor(() => expect(listMock).toHaveBeenCalledTimes(2))
    expect(deleteMock).toHaveBeenCalledTimes(1)
    expect(deleteMock).toHaveBeenCalledWith('p', RUN)
    expect(pullMock).not.toHaveBeenCalled()
  })

  it('Keep calls nothing and puts the question away', async () => {
    await drawn(answer())
    fireEvent.click(await screen.findByRole('button', { name: ROBOT_LINK_COPY.leftovers.delete }))
    fireEvent.click(screen.getByRole('button', { name: ROBOT_LINK_COPY.leftovers.keep }))
    expect(screen.queryByText(CONFIRM)).toBeNull()
    expect(deleteMock).not.toHaveBeenCalled()
    expect(pullMock).not.toHaveBeenCalled()
    expect(listMock).toHaveBeenCalledTimes(1)
  })

  it('calls R4 once however often the confirm is pressed', async () => {
    let settle: (removed: number) => void = () => undefined
    deleteMock.mockReturnValue(new Promise((resolve) => (settle = resolve)))
    await drawn(answer())
    fireEvent.click(await screen.findByRole('button', { name: ROBOT_LINK_COPY.leftovers.delete }))
    const ask = screen.getByText(CONFIRM).closest('[role="group"]') as HTMLElement
    const yes = within(ask).getByRole('button', { name: ROBOT_LINK_COPY.leftovers.delete })
    fireEvent.click(yes)
    fireEvent.click(yes)
    expect(deleteMock).toHaveBeenCalledTimes(1)
    settle(12)
    await waitFor(() => expect(listMock).toHaveBeenCalledTimes(2))
  })
})
