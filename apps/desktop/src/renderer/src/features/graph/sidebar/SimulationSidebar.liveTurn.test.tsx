// The Simulation panel's typed sends against the real chat store (SOLUSDEV-330 P9 review): a
// test's Run and Run on Live Bench pressed while SOL is mid-turn wait for that turn and are then
// sent, never dropped with no word. Only the network, the panel's read and the sidebar opener are
// stand-ins.
import { act, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { SolusEntry } from '../../../lib/api/resources'
import { resetSolChatSessions, sendMessage } from '../../sol/solChatStore'
import { useSolSessionStore } from '../../sol/solSessionStore'
import { decodeBenchSimulation, getBenchSimulation } from './simulationApi'
import { SIMULATION_COPY as C } from './simulationCopy.constants'
import { SimulationSidebar } from './SimulationSidebar'

vi.mock('./simulationApi', async (importOriginal) => ({
  ...(await importOriginal<typeof import('./simulationApi')>()),
  getBenchSimulation: vi.fn()
}))
vi.mock('../../sol/solApi', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../sol/solApi')>()),
  listSolTurns: vi.fn().mockResolvedValue([]),
  listSolConfirmations: vi.fn().mockResolvedValue([]),
  createSolConversation: vi.fn().mockResolvedValue({ id: 'c' })
}))
vi.mock('../../preferences/preferencesStore', () => ({ preferencesForTurn: async () => null }))
vi.mock('../../sol/sidebar/sidebarActions', () => ({ openSidebar: vi.fn() }))

const TEST_ID = '88888888-8888-4888-8888-888888888888'
const PART = '33333333-3333-4333-8333-333333333333'
const SCENE_ID = '0199e0a0-0000-7000-8000-000000000001'
const fetchMock = vi.fn()
const ok = (): Response =>
  ({
    ok: true,
    status: 200,
    body: new ReadableStream<Uint8Array>({ start: (c) => c.close() })
  }) as unknown as Response
const contents = (): unknown[] =>
  fetchMock.mock.calls.map(
    ([, init]) => (JSON.parse((init as RequestInit).body as string) as { content: unknown }).content
  )

const testEntry: SolusEntry = {
  id: TEST_ID,
  section: 'tests',
  subsection: null,
  kind: 'sol',
  author: 'sol',
  text: 'Elbow sweep',
  payload: {
    spec: {
      part_ids: [PART],
      routine: { kind: 'joint_trajectory', duration_s: 10 },
      pass_rule: [{ rule_ids: ['current_over_rating'], part_ids: [] }]
    },
    fingerprint: 'a'.repeat(64)
  },
  name: null,
  artifact_id: null,
  entity_id: 'node-t1',
  media_type: null,
  size_bytes: null,
  created_by: null,
  created_at: '2026-11-22T10:00:00Z',
  updated_at: '2026-11-22T10:00:00Z'
}

async function mount(): Promise<() => void> {
  vi.mocked(getBenchSimulation).mockResolvedValue(
    decodeBenchSimulation({
      runner: true,
      companion: 'connected',
      simulators: [],
      scenes: [
        {
          id: SCENE_ID,
          name: 'rover_sim',
          robot_id: '44444444-4444-4444-8444-444444444444',
          robot_name: 'Rover',
          parts: 6,
          joints: 4,
          compiled: true
        }
      ],
      scenes_more: 0,
      files: [],
      files_more: 0,
      files_dropped: 0,
      roots: null,
      owned_world: null
    })
  )
  const { unmount } = render(
    <SimulationSidebar
      projectId="p"
      tests={[testEntry]}
      testsStatus="ready"
      entities={[]}
      namesStatus="ready"
    />
  )
  await waitFor(() => expect(screen.getByRole('button', { name: C.runOnBench })).toBeEnabled())
  return unmount
}

/** A turn of the person's own, still streaming until `release` answers it. */
async function liveTurn(): Promise<{ release: () => Promise<void> }> {
  let answer: (response: Response) => void = () => undefined
  fetchMock.mockImplementationOnce(() => new Promise<Response>((resolve) => (answer = resolve)))
  let first: Promise<boolean> = Promise.resolve(false)
  act(() => void (first = sendMessage('p', 'hello', 'do')))
  await vi.waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(1))
  return { release: () => act(async () => void (answer(ok()), await first)) }
}

beforeEach(() => {
  vi.clearAllMocks()
  resetSolChatSessions()
  useSolSessionStore.setState({ conversationByProject: { p: 'c' }, streaming: false })
  fetchMock.mockReset().mockImplementation(async () => ok())
  vi.stubGlobal('fetch', fetchMock)
})
afterEach(() => {
  vi.unstubAllGlobals()
})

describe('SimulationSidebar — a typed send while SOL is mid-turn', () => {
  it.each([
    ['Run Elbow sweep', `Run the test ${TEST_ID} in sim.`],
    [C.runOnBench, 'Run a scene on Live Bench.']
  ])('%s waits for the live turn, then goes once', async (button, words) => {
    await mount()
    const live = await liveTurn()
    await userEvent.click(screen.getByRole('button', { name: button }))
    expect(fetchMock).toHaveBeenCalledTimes(1)
    await live.release()
    await vi.waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(2))
    expect(contents()).toEqual(['hello', words])
  })
})

describe('SimulationSidebar — a Run pressed again from a new panel while the first still waits', () => {
  const RUN = 'Run Elbow sweep'
  const words = `Run the test ${TEST_ID} in sim.`
  /** Live Bench opened (the panel went), the person came back to a fresh one. */
  const pressThenComeBack = async (): Promise<void> => {
    const unmount = await mount()
    await userEvent.click(screen.getByRole('button', { name: RUN }))
    unmount()
    await mount()
  }

  it('the second identical press is a no-op: the test runs once', async () => {
    const live = await liveTurn()
    await pressThenComeBack()
    await userEvent.click(screen.getByRole('button', { name: RUN }))
    await live.release()
    await vi.waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(2))
    // The new panel's press is settled once its button is free again: sent, or a no-op.
    await waitFor(() => expect(screen.getByRole('button', { name: RUN })).toBeEnabled())
    expect(contents()).toEqual(['hello', words])
  })

  it('a different press is not blocked by the waiting one', async () => {
    const live = await liveTurn()
    await pressThenComeBack()
    await userEvent.click(screen.getByRole('button', { name: C.runOnBench }))
    await live.release()
    await vi.waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(3))
    expect(contents()).toEqual(['hello', words, 'Run a scene on Live Bench.'])
  })

  it('once the first went out, a new Run of the same test goes again', async () => {
    const live = await liveTurn()
    await pressThenComeBack()
    await live.release()
    await vi.waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(2))
    await userEvent.click(screen.getByRole('button', { name: RUN }))
    await vi.waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(3))
    expect(contents()).toEqual(['hello', words, words])
  })
})

describe('SimulationSidebar — a scene pick pressed again from a new panel while the first waits', () => {
  const picks = (): unknown[] =>
    fetchMock.mock.calls.flatMap(([, init]) => {
      const body = JSON.parse((init as RequestInit).body as string) as { scene?: unknown }
      return body.scene ? [body.scene] : []
    })

  it('the second identical press is a no-op: the scene is picked once', async () => {
    const live = await liveTurn()
    const unmount = await mount()
    await userEvent.click(screen.getByRole('button', { name: 'Run rover_sim' }))
    unmount()
    await mount()
    await userEvent.click(screen.getByRole('button', { name: 'Run rover_sim' }))
    await live.release()
    await vi.waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(2))
    // The new panel's press is settled once its button is free again: sent, or a no-op.
    await waitFor(() => expect(screen.getByRole('button', { name: 'Run rover_sim' })).toBeEnabled())
    expect(picks()).toEqual([SCENE_ID])
  })
})
