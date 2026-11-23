// SOLUSDEV-326 P8-T11: the running routine card is the Step card on the same status poll
// (docs/wireflows/hardware-onboarding.md, "The routine card and its Stop").
import { act, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import type { OpenCard } from '@solus/shared-types'
import { getStepStatus } from '../../lib/api/hardware'
import { decideSolConfirmation } from '../../lib/api/resources'
import { fetchOpenCards } from './cardsApi'
import { CardSlot } from './CardSlot'
import { openCard } from './testing/cards'

vi.mock('./cardsApi', () => ({ fetchOpenCards: vi.fn() }))
vi.mock('../../lib/api/resources', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../lib/api/resources')>()),
  decideSolConfirmation: vi.fn()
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
const card = (): OpenCard =>
  openCard(
    { tool: 'hardware.routine_running' },
    { kind: 'step', title: 'Moving shoulder_pan', primary: 'Done', secondary: 'Stop' }
  )
const tick = (ms = 0): Promise<void> =>
  act(async () => void (await vi.advanceTimersByTimeAsync(ms)))
const reading = (ok: boolean): void => {
  vi.mocked(getStepStatus).mockResolvedValue({
    line: 'Moving: 3.2 s of 4.0 s',
    ok,
    done: 32,
    total: 40
  })
}
async function mount(): Promise<ReturnType<typeof render>> {
  vi.mocked(fetchOpenCards).mockResolvedValue({ card: card(), queued: 0 })
  const view = render(<CardSlot projectId="p1" working={null} showStart={false} {...handlers} />)
  await tick()
  await tick(450)
  return view
}
const press = (name: string): boolean => fireEvent.click(screen.getByRole('button', { name }))

beforeEach(() => {
  vi.useFakeTimers()
  vi.clearAllMocks()
  vi.stubGlobal('matchMedia', (query: string) => ({ matches: false, media: query }))
})
afterEach(() => {
  vi.useRealTimers()
  vi.unstubAllGlobals()
})

it('shows the status line and disables Done while the routine moves; Stop stays enabled', async () => {
  reading(false)
  const view = await mount()
  await tick(1000)
  expect(view.container.querySelector('.hw-card__status')?.textContent).toBe(
    'Moving: 3.2 s of 4.0 s'
  )
  expect(screen.getByRole('button', { name: 'Done' })).toBeDisabled()
  expect(screen.getByRole('button', { name: 'Stop' })).toBeEnabled()
})

it('enables Done once the routine has ended', async () => {
  reading(true)
  await mount()
  await tick(1000)
  expect(screen.getByRole('button', { name: 'Done' })).toBeEnabled()
})

it('Stop posts reject and resumes SOL', async () => {
  reading(false)
  vi.mocked(decideSolConfirmation).mockResolvedValue({ ok: false })
  await mount()
  await tick(1000)
  press('Stop')
  await tick()
  expect(decideSolConfirmation).toHaveBeenCalledWith('p1', 'c1', 'reject')
  expect(handlers.onResume).toHaveBeenCalled()
})

it('Done does not resume SOL unless the outcome says the routine ended', async () => {
  reading(true)
  vi.mocked(decideSolConfirmation).mockResolvedValue({ ok: true, value: { ended: false } })
  await mount()
  await tick(1000)
  press('Done')
  await tick()
  expect(handlers.onResume).not.toHaveBeenCalled()
})

it('Done resumes SOL when the outcome says ended', async () => {
  reading(true)
  vi.mocked(decideSolConfirmation).mockResolvedValue({ ok: true, value: { ended: true } })
  await mount()
  await tick(1000)
  press('Done')
  await tick()
  expect(handlers.onResume).toHaveBeenCalled()
})
