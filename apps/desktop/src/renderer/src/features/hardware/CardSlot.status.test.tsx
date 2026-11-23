// SOLUSDEV-326 P5: the slot's card names its complete action (the open card's stored rows behind
// "more") and shows a live status line while an approved board tool runs
// (docs/wireflows/hardware-onboarding.md "The card and its slot"; code-command-execution.md §5.4).
import { act, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { OpenCard } from '@solus/shared-types'
import { getStepStatus } from '../../lib/api/hardware'
import { decideSolConfirmation, type ConfirmationOutcome } from '../../lib/api/resources'
import { getConfirmationOutput, type ConfirmationOutput } from '../../lib/api/resources.commands'
import { hasCommandOutput } from '../sol/commandCard'
import { fetchOpenCards } from './cardsApi'
import { CardSlot } from './CardSlot'
import { openCard } from './testing/cards'

vi.mock('./cardsApi', () => ({ fetchOpenCards: vi.fn() }))
vi.mock('../../lib/api/resources', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../lib/api/resources')>()),
  decideSolConfirmation: vi.fn()
}))
vi.mock('../../lib/api/resources.commands', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../lib/api/resources.commands')>()),
  getConfirmationOutput: vi.fn()
}))

vi.mock('../../lib/api/hardware', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../lib/api/hardware')>()),
  getStepStatus: vi.fn()
}))

const handlers = {
  onSend: vi.fn(),
  onAnswer: vi.fn(),
  onDecided: vi.fn(),
  onResume: vi.fn(),
  onReceipt: vi.fn()
}
const FLASH = {
  kind: 'approval',
  title: 'Approve: flash nano_sensors',
  primary: 'Approve'
} as const
const flashCard = (over: Partial<OpenCard> = {}): OpenCard =>
  openCard({ tool: 'code.arduino_upload', ...over }, FLASH)

const tick = (ms = 0): Promise<void> =>
  act(async () => void (await vi.advanceTimersByTimeAsync(ms)))

function serve(...cards: (OpenCard | null)[]): void {
  const mock = vi.mocked(fetchOpenCards)
  mock.mockReset()
  cards.slice(0, -1).forEach((c) => mock.mockResolvedValueOnce({ card: c, queued: 0 }))
  mock.mockResolvedValue({ card: cards.at(-1) ?? null, queued: 0 })
}

async function mount(): Promise<ReturnType<typeof render>> {
  const view = render(<CardSlot projectId="p1" working={null} showStart={false} {...handlers} />)
  await tick()
  await tick(450) // past the arrival guard
  return view
}

const output = (text: string, cursor: number): ConfirmationOutput => ({
  chunks: text ? [{ sequence: cursor, stream: 'stderr', text }] : [],
  cursor,
  complete: false,
  truncated: false
})

/** A decision that stays in flight until the test settles it. */
function pendingDecision(): (outcome?: ConfirmationOutcome) => void {
  let settle: (outcome: ConfirmationOutcome) => void = () => undefined
  vi.mocked(decideSolConfirmation).mockReturnValue(
    new Promise((resolve) => {
      settle = resolve
    })
  )
  return (outcome = { ok: true }) => settle(outcome)
}

const press = (name: string): boolean => fireEvent.click(screen.getByRole('button', { name }))
const status = (view: ReturnType<typeof render>): string | null =>
  view.container.querySelector('.hw-card__status')?.textContent ?? null

beforeEach(() => {
  vi.useFakeTimers()
  vi.setSystemTime(Date.parse('2026-11-17T10:00:00Z'))
  vi.clearAllMocks()
  vi.stubGlobal('matchMedia', (query: string) => ({ matches: false, media: query }))
  vi.mocked(getConfirmationOutput).mockResolvedValue(output('', 0))
})
afterEach(() => {
  vi.useRealTimers()
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

describe('the complete action', () => {
  const ROWS = [{ label: 'Content', before: 'usb:5B42134331', after: 'usb:port-5-1.2.3' }]

  it('"more" on the open card shows its stored rows', async () => {
    serve(flashCard({ preview: ROWS }))
    await mount()
    press('more')
    expect(screen.getByRole('listitem')).toHaveTextContent(
      'Contentusb:5B42134331 → usb:port-5-1.2.3'
    )
  })

  it('an expired card shows none of them: it can no longer be approved', async () => {
    serve(flashCard({ preview: ROWS, expires_at: '2026-11-17T10:00:10+00:00' }))
    await mount()
    await tick(10_000)
    expect(screen.getByRole('heading', { level: 3 })).toHaveTextContent('This card expired')
    expect(screen.queryByRole('button', { name: 'more' })).toBeNull()
  })
})

describe('the live status line', () => {
  it('both board tools stream their output', () => {
    expect(hasCommandOutput('code.arduino_upload')).toBe(true)
    expect(hasCommandOutput('code.arduino_read_chip')).toBe(true)
    expect(hasCommandOutput('code.arduino_compile')).toBe(false)
  })

  it('shows the newest output line each second while the approval runs, then stops', async () => {
    serve(flashCard(), null)
    const settle = pendingDecision()
    vi.mocked(getConfirmationOutput)
      .mockResolvedValueOnce(output('avrdude: writing flash\n', 3))
      .mockResolvedValueOnce(output('', 3))
      .mockResolvedValueOnce(output('Writing | ### | 40%\rWriting | ##### | 80%\nReading back', 9))
    const view = await mount()
    expect(status(view)).toBeNull()
    press('Approve')
    await tick(999)
    expect(getConfirmationOutput).not.toHaveBeenCalled()
    await tick(1)
    expect(getConfirmationOutput).toHaveBeenLastCalledWith('p1', 'c1', 0)
    expect(status(view)).toBe('avrdude: writing flash')
    await tick(1000)
    // Nothing new: the last line stays, and the read goes on from the cursor.
    expect(getConfirmationOutput).toHaveBeenLastCalledWith('p1', 'c1', 3)
    expect(status(view)).toBe('avrdude: writing flash')
    await tick(1000)
    expect(status(view)).toBe('Reading back')
    expect(screen.getByRole('button', { name: 'Approve' })).toBeInTheDocument()

    settle()
    await tick()
    expect(screen.getByRole('button', { name: 'Approved' })).toBeInTheDocument()
    expect(status(view)).toBeNull()
    await tick(5000)
    expect(getConfirmationOutput).toHaveBeenCalledTimes(3)
  })

  it('is one line of at most 120 characters with control characters stripped', async () => {
    serve(flashCard({ tool: 'code.arduino_read_chip' }), null)
    pendingDecision()
    vi.mocked(getConfirmationOutput).mockResolvedValue(
      output(`first\n\u001b[32m\u0007re\u0000ading\u001b[0m ${'x'.repeat(200)}\n\n`, 1)
    )
    const view = await mount()
    press('Approve')
    await tick(1000)
    expect(status(view)).toBe(`reading ${'x'.repeat(112)}`)
  })

  it('is printed as text and is not announced each second', async () => {
    serve(flashCard(), null)
    pendingDecision()
    vi.mocked(getConfirmationOutput).mockResolvedValue(output('<img src=x onerror=alert(1)>', 1))
    const view = await mount()
    press('Approve')
    await tick(1000)
    const line = view.container.querySelector('.hw-card__status')
    expect(line).toHaveTextContent('<img src=x onerror=alert(1)>')
    expect(line?.querySelector('img')).toBeNull()
    expect(line).toHaveAttribute('aria-live', 'off')
  })

  it('never reads output for a tool that streams none, for "Not now", or for an edit', async () => {
    pendingDecision()
    serve(openCard(), null)
    const first = await mount()
    press('Add')
    await tick(3000)
    first.unmount()

    serve(flashCard(), null)
    const second = await mount()
    press('Not now')
    await tick(3000)
    second.unmount()

    serve(openCard({ tool: 'code.arduino_upload' }, { field: { label: 'Name', value: 'a' } }), null)
    await mount()
    fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'b' } })
    press('Add')
    await tick(3000)
    expect(getConfirmationOutput).not.toHaveBeenCalled()
  })

  it('a failed output read costs the line only: the decision still lands', async () => {
    serve(flashCard(), null)
    const settle = pendingDecision()
    vi.mocked(getConfirmationOutput).mockRejectedValue(new Error('offline'))
    const view = await mount()
    press('Approve')
    await tick(2000)
    expect(status(view)).toBeNull()
    settle()
    await tick()
    expect(screen.getByRole('button', { name: 'Approved' })).toBeInTheDocument()
    expect(handlers.onDecided).toHaveBeenCalledWith(expect.anything(), 'approve')
  })

  it('stops reading when the slot unmounts mid-run', async () => {
    serve(flashCard(), null)
    pendingDecision()
    const view = await mount()
    press('Approve')
    await tick(1000)
    view.unmount()
    await tick(5000)
    expect(getConfirmationOutput).toHaveBeenCalledTimes(1)
  })

  it('reduced motion is unaffected: the line shows and the card leaves in 120 ms', async () => {
    vi.stubGlobal('matchMedia', (query: string) => ({ matches: true, media: query }))
    serve(flashCard(), null)
    const settle = pendingDecision()
    vi.mocked(getConfirmationOutput).mockResolvedValue(output('writing', 1))
    const view = await mount()
    press('Approve')
    await tick(1000)
    expect(status(view)).toBe('writing')
    settle()
    await tick()
    await tick(600)
    expect(screen.getByRole('region')).toHaveAttribute('data-leaving', 'true')
    await tick(120)
    expect(screen.queryByRole('region')).toBeNull()
  })
})

describe('a guided step card', () => {
  const STEP = {
    kind: 'step',
    title: 'Connect only the gripper motor',
    primary: 'Set it to ID 6',
    secondary: 'Stop'
  } as const
  const stepCard = (): OpenCard => openCard({ tool: 'hardware.guided_step' }, STEP)
  const primary = (): HTMLElement => screen.getByRole('button', { name: 'Set it to ID 6' })
  const reading = (line: string, ok: boolean, done = 0): void => {
    vi.mocked(getStepStatus).mockResolvedValue({ line, ok, done, total: 4 })
  }

  it('draws the route line and progress; the primary waits while not ok, Stop stays enabled', async () => {
    serve(stepCard())
    reading('0 motors seen', false, 1)
    const view = await mount()
    await tick(1000)
    expect(status(view)).toBe('0 motors seen')
    expect(screen.getByRole('progressbar')).toHaveAttribute('aria-valuenow', '25')
    expect(primary()).toBeDisabled()
    expect(primary()).toHaveAttribute('aria-disabled', 'true')
    expect(screen.getByRole('button', { name: 'Stop' })).toBeEnabled()
  })

  it('enables the primary once the line says ok, and again when the route answers null', async () => {
    serve(stepCard())
    reading('ready', true)
    await mount()
    await tick(1000)
    expect(primary()).toBeEnabled()
    reading('moved', false)
    await tick(1000)
    expect(primary()).toBeDisabled()
    vi.mocked(getStepStatus).mockResolvedValue(null)
    await tick(1000)
    expect(primary()).toBeEnabled()
  })

  it('Stop decides while a step runs, and polling ends with the press', async () => {
    serve(stepCard(), null)
    reading('x', false)
    vi.mocked(decideSolConfirmation).mockResolvedValue({ ok: false })
    await mount()
    await tick(1000)
    press('Stop')
    await tick()
    expect(decideSolConfirmation).toHaveBeenCalledWith('p1', 'c1', 'reject')
    const calls = vi.mocked(getStepStatus).mock.calls.length
    await tick(3000)
    expect(vi.mocked(getStepStatus).mock.calls.length).toBe(calls)
  })

  it('a press inside the arrival guard decides nothing, even with the primary enabled', async () => {
    serve(stepCard())
    vi.mocked(getStepStatus).mockResolvedValue(null)
    render(<CardSlot projectId="p1" working={null} showStart={false} {...handlers} />)
    await tick()
    press('Set it to ID 6')
    expect(decideSolConfirmation).not.toHaveBeenCalled()
  })

  it('never reads the status route for another card', async () => {
    serve(flashCard())
    await mount()
    await tick(3000)
    expect(getStepStatus).not.toHaveBeenCalled()
  })
})
