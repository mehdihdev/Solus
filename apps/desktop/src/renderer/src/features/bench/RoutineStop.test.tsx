// SOLUSDEV-326 P8-T11: the Live Bench Stop (docs/wireflows/hardware-onboarding.md, "The Live Bench Stop").
import { act, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import type { OpenCard } from '@solus/shared-types'
import { getStepStatus } from '../../lib/api/hardware'
import { decideSolConfirmation } from '../../lib/api/resources'
import { fetchOpenCards } from '../hardware/cardsApi'
import { openCard } from '../hardware/testing/cards'
import { RoutineStop } from './RoutineStop'

vi.mock('../hardware/cardsApi', () => ({ fetchOpenCards: vi.fn() }))
vi.mock('../../lib/api/resources', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../lib/api/resources')>()),
  decideSolConfirmation: vi.fn()
}))
vi.mock('../../lib/api/hardware', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../lib/api/hardware')>()),
  getStepStatus: vi.fn()
}))

const routine = (): OpenCard =>
  openCard({ tool: 'hardware.routine_running' }, { kind: 'step', receipt: '', secondary: 'Stop' })
const tick = (ms = 0): Promise<void> =>
  act(async () => void (await vi.advanceTimersByTimeAsync(ms)))
const serve = (open: OpenCard | null): void =>
  void vi.mocked(fetchOpenCards).mockResolvedValue({ card: open, queued: 0 })
const mount = async (robotIds: readonly string[] = ['r1']): Promise<void> => {
  render(<RoutineStop projectId="p1" robotIds={robotIds} />)
  await tick()
}
const moving = (ok = false, robot_id = 'r1'): void =>
  void vi
    .mocked(getStepStatus)
    .mockResolvedValue({ line: 'Moving', ok, done: 1, total: 40, robot_id })

beforeEach(() => {
  vi.useFakeTimers()
  vi.clearAllMocks()
  moving()
})
afterEach(() => vi.useRealTimers())

it('shows one Stop while this robot routine runs, and Stop posts reject', async () => {
  serve(routine())
  vi.mocked(decideSolConfirmation).mockResolvedValue({ ok: false })
  await mount()
  fireEvent.click(screen.getByRole('button', { name: 'Stop' }))
  await tick()
  expect(decideSolConfirmation).toHaveBeenCalledTimes(1)
  expect(decideSolConfirmation).toHaveBeenCalledWith('p1', 'c1', 'reject')
})

it('is absent for another robot', async () => {
  serve(routine())
  moving(false, 'other')
  await mount()
  expect(screen.queryByRole('button', { name: 'Stop' })).toBeNull()
})

it('is absent for a card that is not a routine row', async () => {
  serve(openCard({ tool: 'hardware.guided_step' }))
  await mount()
  expect(screen.queryByRole('button', { name: 'Stop' })).toBeNull()
})

it('is absent with no open card', async () => {
  serve(null)
  await mount()
  expect(screen.queryByRole('button', { name: 'Stop' })).toBeNull()
})

it('disappears when the routine ends', async () => {
  serve(routine())
  await mount()
  expect(screen.getByRole('button', { name: 'Stop' })).toBeInTheDocument()
  moving(true)
  await tick(1000)
  expect(screen.queryByRole('button', { name: 'Stop' })).toBeNull()
})

it('takes no focus on its own and never approves', async () => {
  serve(routine())
  await mount()
  const stop = screen.getByRole('button', { name: 'Stop' })
  expect(stop).not.toHaveFocus()
  fireEvent.keyDown(stop, { key: ' ' })
  fireEvent.keyDown(stop, { key: 'Enter' })
  expect(decideSolConfirmation).not.toHaveBeenCalledWith('p1', 'c1', 'approve')
})

it('is absent when no session on this bench observes the moving robot', async () => {
  serve(routine())
  await mount([])
  expect(screen.queryByRole('button', { name: 'Stop' })).toBeNull()
})

const FAILED = 'Stop did not reach Solus: press it again, or use the Hardware page.'

it('shows before the first status poll answers', async () => {
  serve(routine())
  vi.mocked(getStepStatus).mockReturnValue(new Promise(() => undefined))
  await mount()
  expect(screen.getByRole('button', { name: 'Stop' })).toBeInTheDocument()
})

it('shows a live error and keeps Stop enabled when the reject fails, clearing on success', async () => {
  serve(routine())
  vi.mocked(decideSolConfirmation).mockRejectedValueOnce(new Error('429'))
  await mount()
  fireEvent.click(screen.getByRole('button', { name: 'Stop' }))
  await tick()
  expect(screen.getByText(FAILED)).toHaveAttribute('aria-live', 'assertive')
  expect(screen.getByRole('button', { name: 'Stop' })).toBeEnabled()
  vi.mocked(decideSolConfirmation).mockResolvedValueOnce({ ok: false })
  fireEvent.click(screen.getByRole('button', { name: 'Stop' }))
  await tick()
  expect(screen.queryByText(FAILED)).toBeNull()
})

it('disappears within 0.5 s of the end', async () => {
  serve(routine())
  await mount()
  moving(true)
  await tick(500)
  expect(screen.queryByRole('button', { name: 'Stop' })).toBeNull()
})

it('shows within 1 s of the routine row appearing, not at the next 5 s read', async () => {
  serve(null)
  await mount()
  expect(screen.queryByRole('button', { name: 'Stop' })).toBeNull()
  serve(routine())
  await tick(1000)
  expect(screen.getByRole('button', { name: 'Stop' })).toBeInTheDocument()
})

it('reads the open cards again at once after a Stop press', async () => {
  serve(routine())
  vi.mocked(decideSolConfirmation).mockResolvedValue({ ok: false })
  await mount()
  const before = vi.mocked(fetchOpenCards).mock.calls.length
  fireEvent.click(screen.getByRole('button', { name: 'Stop' }))
  await tick()
  expect(vi.mocked(fetchOpenCards).mock.calls.length).toBeGreaterThan(before)
})

it('reads no faster when this bench has no robot', async () => {
  serve(null)
  await mount([])
  const before = vi.mocked(fetchOpenCards).mock.calls.length
  await tick(3000)
  expect(vi.mocked(fetchOpenCards).mock.calls.length).toBe(before)
})
