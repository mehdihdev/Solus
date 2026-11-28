// SOLUSDEV-330 P9-17: the add menu's Simulation row, on the screen. Its [Open] asks for the
// Simulation node, closes the menu and goes to the Workspace through the shell's onNavigate.
import { fireEvent, render, screen, within } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { api } from '../../lib/api/client'
import * as resources from '../../lib/api/resources'
import { useWorkspaceStore } from '../../store/workspaceStore'
import { takeSimulationNodeRequest } from '../graph/simulationAnchor'
import * as solApi from '../sol/solApi'
import { resetSolChatSessions } from '../sol/solChatStore'
import { useSolSessionStore } from '../sol/solSessionStore'
import { useSolSidebarStore } from '../sol/sidebar/solSidebarStore'
import { useShellStore } from '../workspace/shellStore'
import { BenchScreen } from './BenchScreen'
import { BENCH_COPY } from './benchCopy.constants'
import { benchSampleRing } from './data/benchSampleRing'
import { useBenchFindingFocusStore } from './findings/benchFindingFocusStore'
import { useBenchLayoutStore } from './layout/benchLayoutStore'
import { useOpenedSessionFindings } from './sessions/openedSessionFindings'

vi.mock('../../lib/api/client', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../lib/api/client')>()),
  api: { request: vi.fn(), requestPage: vi.fn() }
}))
vi.mock('../sol/solApi', async (importOriginal) => ({
  ...(await importOriginal<typeof solApi>()),
  listSolConfirmations: vi.fn(async () => []),
  listSolTurns: vi.fn(async () => []),
  createSolConversation: vi.fn(),
  streamSolMessage: vi.fn()
}))
vi.mock('../../lib/api/resources', async (importOriginal) => ({
  ...(await importOriginal<typeof resources>()),
  classifyQuery: vi.fn(() => new Promise(() => undefined))
}))
vi.mock('../sol/ProcessStrip', () => ({ ProcessStrip: () => null }))

const requestMock = vi.mocked(api.request)
const pageMock = vi.mocked(api.requestPage)
const PROJECT = 'p1'

function answer(called: string): unknown {
  if (called.includes('/bench/part-views')) return { parts: [], complete: true }
  if (called.endsWith('/bench/sessions')) return []
  if (called.includes('/bench/runs?')) return { runs: [], next_cursor: null }
  if (called.includes('/bench/telemetry-devices')) return { device_ids: [] }
  if (called.includes('/bench/device-recent')) return { devices: [] }
  return []
}

beforeEach(() => {
  vi.clearAllMocks()
  localStorage.clear()
  takeSimulationNodeRequest()
  useWorkspaceStore.getState().reset()
  useShellStore.getState().reset()
  useSolSidebarStore.getState().reset()
  useBenchFindingFocusStore.getState().resetScope()
  benchSampleRing.reset()
  useOpenedSessionFindings.setState({ counts: new Map() })
  resetSolChatSessions()
  useSolSessionStore.setState({ streaming: false, conversationByProject: {} })
  useBenchLayoutStore.getState().open({ email: null, projectId: 'reset' })
  useBenchLayoutStore.getState().open({ email: null, projectId: PROJECT })
  useWorkspaceStore.setState({ linked: true, project: { id: PROJECT, name: 'Rover MK2' } })
  requestMock.mockImplementation(async (called: string) => answer(called) as never)
  pageMock.mockImplementation(
    async () => ({ data: [], meta: { has_next: false, next_cursor: null } }) as never
  )
})

async function pressSimulationOpen(): Promise<void> {
  fireEvent.click(await screen.findByRole('button', { name: BENCH_COPY.empty.title }))
  const menu = await screen.findByRole('dialog', { name: BENCH_COPY.menu.title })
  const { sim } = BENCH_COPY.menu
  fireEvent.click(within(menu).getByRole('button', { name: `${sim.open} ${sim.title}` }))
}

describe('BenchScreen: the add menu’s Simulation row', () => {
  it('goes to the Workspace once, asks for the Simulation node and closes the menu', async () => {
    const onNavigate = vi.fn()
    render(<BenchScreen onNavigate={onNavigate} />)
    await pressSimulationOpen()
    expect(onNavigate).toHaveBeenCalledTimes(1)
    expect(onNavigate).toHaveBeenCalledWith('workspace')
    expect(takeSimulationNodeRequest()).toBe(true)
    expect(takeSimulationNodeRequest()).toBe(false)
    expect(screen.queryByRole('dialog')).toBeNull()
  })

  it('without onNavigate still asks for the node and closes the menu', async () => {
    render(<BenchScreen />)
    await pressSimulationOpen()
    expect(takeSimulationNodeRequest()).toBe(true)
    expect(screen.queryByRole('dialog')).toBeNull()
  })
})
