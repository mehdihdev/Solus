// The Simulation node's panel (SOLUSDEV-330 P9-15, spec 1.12 and 1.13): its sections in order
// with their words, the empty and failure lines, a test's row, and the three sends, each a bench
// turn with Do and forced confirmation that opens Live Bench.
import { act, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { Entity, SolusEntry } from '../../../lib/api/resources'
import { openSidebar } from '../../sol/sidebar/sidebarActions'
import { sendBenchScene } from '../../sol/solCardTurns'
import { sendMessage } from '../../sol/solChatStore'
import { decodeBenchSimulation, getBenchSimulation, type BenchSimulation } from './simulationApi'
import { SIMULATION_COPY as C } from './simulationCopy.constants'
import { SimulationSidebar, type SimulationSidebarProps } from './SimulationSidebar'
import componentSource from './SimulationSidebar.tsx?raw'

vi.mock('./simulationApi', async (importOriginal) => ({
  ...(await importOriginal<typeof import('./simulationApi')>()),
  getBenchSimulation: vi.fn()
}))
vi.mock('../../sol/solCardTurns', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../sol/solCardTurns')>()),
  sendBenchScene: vi.fn(async () => true)
}))
vi.mock('../../sol/solChatStore', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../sol/solChatStore')>()),
  sendMessage: vi.fn(async () => true)
}))
vi.mock('../../sol/sidebar/sidebarActions', () => ({ openSidebar: vi.fn() }))

const SCENE_ID = '11111111-1111-4111-8111-111111111111'
const ROBOT_ID = '22222222-2222-4222-8222-222222222222'
const PART_A = '33333333-3333-4333-8333-333333333333'
const PART_B = '44444444-4444-4444-8444-444444444444'
const SESSION_ID = '55555555-5555-4555-8555-555555555555'
const TEST_ID = '88888888-8888-4888-8888-888888888888'
const HEX = 'a'.repeat(64)
const XSS = '<img src=x onerror=alert(1)>'
const BENCH_TURN = { actionMode: 'do', forceConfirmation: true, surface: 'bench' }

const simulator = (
  provider: string,
  over: Record<string, unknown> = {}
): Record<string, unknown> => ({
  provider,
  on_server: false,
  installed: true,
  version: null,
  connected: true,
  runnable: true,
  owned_running: 0,
  attached_running: 0,
  reason: null,
  ...over
})
const scene = (over: Record<string, unknown> = {}): Record<string, unknown> => ({
  id: SCENE_ID,
  name: 'rover_sim',
  robot_id: ROBOT_ID,
  robot_name: 'Rover',
  parts: 6,
  joints: 4,
  compiled: true,
  ...over
})

/** The server's `BenchSimulationOut` (spec 1.11), decoded as the client decodes it. */
function simulation(over: Record<string, unknown> = {}): BenchSimulation {
  return decodeBenchSimulation({
    runner: true,
    companion: 'connected',
    simulators: [simulator('gazebo', { version: 'Harmonic' })],
    scenes: [scene()],
    scenes_more: 0,
    files: [{ provider: 'gazebo', ref: 'worlds/arena.sdf' }],
    files_more: 0,
    files_dropped: 0,
    roots: 1,
    owned_world: null,
    ...over
  })
}

/** A stored `StoredBenchTest` (spec 1.3). */
function storedTest(over: Record<string, unknown> = {}): Record<string, unknown> {
  return {
    schema_version: 1,
    spec: {
      schema_version: 1,
      part_ids: [PART_A, PART_B],
      routine: {
        kind: 'joint_trajectory',
        duration_s: 10.0,
        waypoints: [{ t_s: 5.0, targets: [{ part_id: PART_A, rad: 1.2 }] }],
        sweep: null
      },
      pass_rule: [
        {
          rule_ids: ['current_over_rating', 'position_tracking_error'],
          part_ids: [],
          severity_at_least: 'warning'
        }
      ],
      notes: ''
    },
    fingerprint: HEX,
    last_result: null,
    running: null,
    ...over
  }
}

function testEntry(payload: unknown, over: Partial<SolusEntry> = {}): SolusEntry {
  return {
    id: TEST_ID,
    section: 'tests',
    subsection: null,
    kind: 'sol',
    author: 'sol',
    text: 'Elbow sweep',
    payload: payload as Record<string, unknown>,
    name: null,
    artifact_id: null,
    entity_id: 'node-t1',
    media_type: null,
    size_bytes: null,
    created_by: null,
    created_at: '2026-11-22T10:00:00Z',
    updated_at: '2026-11-22T10:00:00Z',
    ...over
  }
}

const elbow: Entity = {
  id: PART_A,
  type: 'part',
  domain: 'mechanical',
  name: 'Elbow servo',
  source_key: 'onshape:a'
}

const onOpenBench = vi.fn()

type LoadState = Pick<SimulationSidebarProps, 'testsStatus' | 'namesStatus'>

async function mount(
  read: BenchSimulation | Error = simulation(),
  tests: SolusEntry[] = [testEntry(storedTest())],
  { testsStatus = 'ready', namesStatus = 'ready' }: Partial<LoadState> = {}
): Promise<void> {
  if (read instanceof Error) vi.mocked(getBenchSimulation).mockRejectedValue(read)
  else vi.mocked(getBenchSimulation).mockResolvedValue(read)
  render(
    <SimulationSidebar
      projectId="p1"
      tests={tests}
      testsStatus={testsStatus}
      entities={[elbow]}
      namesStatus={namesStatus}
      onOpenBench={onOpenBench}
    />
  )
  await waitFor(() => expect(screen.queryByRole('status', { name: 'Loading' })).toBeNull())
}

const region = (name: string | RegExp): ReturnType<typeof within> =>
  within(screen.getByRole('region', { name }))

beforeEach(() => {
  vi.clearAllMocks()
})
afterEach(() => {
  vi.useRealTimers()
})

describe('SimulationSidebar — sections', () => {
  it('lists its sections in order, with their words', async () => {
    await mount()
    expect(screen.getByRole('heading', { level: 2 })).toHaveTextContent(C.title)
    expect(screen.getByText(C.sub)).toBeInTheDocument()
    expect(screen.getAllByRole('region').map((r) => r.getAttribute('aria-label'))).toEqual([
      C.simulators.title,
      C.files.title(1),
      C.scenes.title(1),
      C.tests.title(1),
      C.runOnBench
    ])
    expect(region(C.simulators.title).getByText(C.simulators.chip)).toBeInTheDocument()
    expect(region(C.simulators.title).getByText(C.simulators.setup)).toBeInTheDocument()
    expect(screen.getByText(C.runOnBenchSub)).toBeInTheDocument()
    expect(getBenchSimulation).toHaveBeenCalledExactlyOnceWith('p1')
  })

  it('shows the sync line under the scene files heading and nowhere else', async () => {
    await mount()
    expect(screen.getAllByText(C.files.sync)).toHaveLength(1)
    expect(region(C.files.title(1)).getByText(C.files.sync)).toBeInTheDocument()
    expect(region(C.files.title(1)).getByText('worlds/arena.sdf')).toBeInTheDocument()
    expect(region(C.files.title(1)).getByText(C.files.hint)).toBeInTheDocument()
  })

  it('draws a scene file name in its own case, never uppercased (P9 item 12)', async () => {
    await mount()
    const name = region(C.files.title(1)).getByText('worlds/arena.sdf')
    expect(name).toHaveStyle({ textTransform: 'none' })
  })

  it('says each simulator in its own words; an unknown provider shows its word', async () => {
    await mount(
      simulation({
        simulators: [
          simulator('gazebo', { version: 'Harmonic' }),
          simulator('isaac', { installed: false, connected: false, runnable: false }),
          simulator('mujoco', { on_server: true, version: '3.2.0' }),
          simulator('webots'),
          simulator('ros', { installed: null, reason: 'The companion is offline.' })
        ]
      })
    )
    const sims = region(C.simulators.title)
    expect(sims.getByText(C.simulators.yours('Gazebo', 'Harmonic'))).toBeInTheDocument()
    expect(sims.getByText(C.simulators.notInstalled('Isaac Sim'))).toBeInTheDocument()
    expect(sims.getByText(C.simulators.thisSolus('MuJoCo'))).toBeInTheDocument()
    expect(sims.getByText(C.simulators.yours('webots', null))).toBeInTheDocument()
    expect(sims.getByText('ros')).toBeInTheDocument()
    expect(sims.getByText('The companion is offline.')).toBeInTheDocument()
  })

  it('leaves out a server simulator that is not installed on this Solus', async () => {
    await mount(
      simulation({ simulators: [simulator('mujoco', { on_server: true, installed: false })] })
    )
    expect(region(C.simulators.title).queryByText(/MuJoCo/)).toBeNull()
  })

  it('words a row on this Solus from on_server, never from the provider word', async () => {
    await mount(
      simulation({
        simulators: [
          simulator('newsim', { on_server: true }),
          simulator('othersim', { on_server: false })
        ]
      })
    )
    const sims = region(C.simulators.title)
    expect(sims.getByText(C.simulators.thisSolus('newsim'))).toBeInTheDocument()
    expect(sims.queryByText(C.simulators.thisSolus('othersim'))).toBeNull()
    expect(sims.getByText(C.simulators.yours('othersim', null))).toBeInTheDocument()
  })

  it('names no provider in its own source (the copy file holds the display names)', () => {
    expect(componentSource).not.toMatch(/mujoco|gazebo|isaac/i)
  })
})

describe('SimulationSidebar — empty and failure states', () => {
  it('says what is missing in each empty section', async () => {
    await mount(simulation({ simulators: [], scenes: [], files: [] }), [])
    expect(region(C.files.title(0)).getByText(C.files.sync)).toBeInTheDocument()
    expect(region(C.files.title(0)).queryByText(C.files.hint)).toBeNull()
    expect(region(C.scenes.title(0)).getByText(C.scenes.empty)).toBeInTheDocument()
    expect(region(C.tests.title(0)).getByText(C.tests.empty)).toBeInTheDocument()
    expect(region(C.simulators.title).getByText(C.simulators.setup)).toBeInTheDocument()
  })

  it('asks for the companion when none is connected', async () => {
    await mount(simulation({ companion: 'not_connected', files: [] }))
    expect(region(C.simulators.title).getByText(C.simulators.noCompanion)).toBeInTheDocument()
    expect(screen.queryByText(C.simulators.setup)).toBeNull()
  })

  it('says the computer did not answer in time', async () => {
    await mount(simulation({ companion: 'timed_out', files: [] }))
    expect(region(C.simulators.title).getByText(C.simulators.timedOut)).toBeInTheDocument()
    expect(screen.queryByText(C.simulators.setup)).toBeNull()
  })

  it("says a failed read in the client's words and still lists the tests", async () => {
    await mount(new Error('Too many simulation reads; wait a minute'))
    expect(screen.getByRole('alert')).toHaveTextContent('Too many simulation reads; wait a minute')
    expect(region(C.tests.title(1)).getByText('Elbow sweep')).toBeInTheDocument()
    const tests = region(C.tests.title(1))
    expect(tests.getByRole('button', { name: 'Run Elbow sweep' })).toBeDisabled()
    expect(tests.getByRole('button', { name: 'Run Elbow sweep on hardware' })).toBeDisabled()
    expect(screen.getByRole('button', { name: C.runOnBench })).toBeDisabled()
  })

  it('puts the hosted line on every Run row when this API has no local runner', async () => {
    await mount(simulation({ runner: false }))
    const runs = screen.getAllByRole('button', { name: /Run/ })
    expect(runs).toHaveLength(4)
    for (const run of runs) expect(run).toBeDisabled()
    expect(screen.getAllByText(C.hosted)).toHaveLength(3)
  })

  it("says a teammate's world is still running, never for one's own", async () => {
    await mount(simulation({ owned_world: { provider: 'gazebo', yours: false } }))
    expect(screen.getByText(C.worldRunning)).toBeInTheDocument()
  })

  it('says nothing of a world that is yours', async () => {
    await mount(simulation({ owned_world: { provider: 'gazebo', yours: true } }))
    expect(screen.queryByText(C.worldRunning)).toBeNull()
  })

  it('renders 200 scenes and 500 files with the counts left out', async () => {
    const files = Array.from({ length: 500 }, (_, i) => ({ provider: 'gazebo', ref: `w/${i}.sdf` }))
    const scenes = Array.from({ length: 200 }, (_, i) =>
      scene({ id: `${String(i).padStart(8, '0')}-1111-4111-8111-111111111111`, name: `m${i}` })
    )
    await mount(simulation({ files, scenes, files_more: 7, scenes_more: 3, files_dropped: 2 }), [])
    const models = region(C.scenes.title(203))
    expect(models.getAllByRole('button', { name: /Run/ })).toHaveLength(200)
    expect(models.getByText(C.scenes.more(3))).toBeInTheDocument()
    const found = region(C.files.title(507))
    expect(found.getAllByRole('listitem')).toHaveLength(500)
    expect(found.getByText(C.files.more(7))).toBeInTheDocument()
    expect(found.getByText(C.files.dropped(2))).toBeInTheDocument()
  })
})

describe('SimulationSidebar — rows', () => {
  it('shows a model with its parts and joints, no simulator word and a Run', async () => {
    await mount()
    const models = region(C.scenes.title(1))
    expect(models.getByText('rover_sim')).toBeInTheDocument()
    expect(models.getByText(C.scenes.line(6, 4))).toBeInTheDocument()
    expect(models.getByRole('button', { name: 'Run rover_sim' })).toBeEnabled()
    const words = models.getByRole('list').textContent ?? ''
    expect(words).not.toMatch(/gazebo|isaac|mujoco|this computer|this Solus/i)
  })

  it('gives a file row no Run', async () => {
    await mount()
    expect(region(C.files.title(1)).queryByRole('button')).toBeNull()
  })

  it("shows a test's name, its parts in the viewer's words, its rules and its status", async () => {
    await mount()
    const tests = region(C.tests.title(1))
    expect(tests.getByText('Elbow sweep')).toBeInTheDocument()
    expect(tests.getByText(`Elbow servo, ${C.tests.hiddenPart}`)).toBeInTheDocument()
    expect(tests.getByText(C.tests.rules(2))).toBeInTheDocument()
    expect(tests.getByText(C.status.never)).toBeInTheDocument()
    expect(tests.getByText(C.tests.hardware)).toBeInTheDocument()
    expect(tests.getByRole('button', { name: 'Run Elbow sweep' })).toBeEnabled()
  })

  it('gives a test row a Run and a Run on hardware, with the new line and not the old', async () => {
    await mount()
    const tests = region(C.tests.title(1))
    expect(tests.getByRole('button', { name: 'Run Elbow sweep' })).toHaveTextContent(/^Run$/)
    const hardware = tests.getByRole('button', { name: 'Run Elbow sweep on hardware' })
    expect(hardware).toHaveTextContent('Run on hardware')
    expect(hardware).toBeEnabled()
    expect(
      tests.getByText('On hardware it runs in your own live session, after you approve its card.')
    ).toBeInTheDocument()
    expect(screen.queryByText(/once hardware routines are available/)).toBeNull()
  })

  it('shows the hosted line once on a test row that has two Runs', async () => {
    await mount(simulation({ runner: false }), [testEntry(storedTest())])
    expect(region(C.tests.title(1)).getAllByText(C.hosted)).toHaveLength(1)
  })
})

describe('SimulationSidebar — tests and part names not read yet are not "nothing there"', () => {
  it('says the tests are loading while .solus is read, with no count and no empty line', async () => {
    await mount(simulation(), [], { testsStatus: 'loading' })
    const tests = region(C.tests.label)
    expect(tests.getByText(C.tests.loading)).toBeInTheDocument()
    expect(screen.queryByText(C.tests.empty)).toBeNull()
    expect(screen.queryByRole('region', { name: C.tests.title(0) })).toBeNull()
  })

  it('says the tests could not be read when .solus failed, with no empty line', async () => {
    await mount(simulation(), [], { testsStatus: 'offline' })
    expect(region(C.tests.label).getByText(C.tests.offline)).toBeInTheDocument()
    expect(screen.queryByText(C.tests.empty)).toBeNull()
  })

  it('says no test only once .solus answered with none', async () => {
    await mount(simulation(), [])
    expect(region(C.tests.title(0)).getByText(C.tests.empty)).toBeInTheDocument()
    expect(screen.queryByText(C.tests.loading)).toBeNull()
  })

  it('names a part the snapshot does not hold yet as loading, never as hidden', async () => {
    await mount(simulation(), undefined, { namesStatus: 'loading' })
    const tests = region(C.tests.title(1))
    expect(tests.getByText(`Elbow servo, ${C.tests.partLoading}`)).toBeInTheDocument()
    expect(tests.queryByText(new RegExp(C.tests.hiddenPart))).toBeNull()
  })

  it('names a part as unread when the snapshot failed, never as hidden', async () => {
    await mount(simulation(), undefined, { namesStatus: 'unread' })
    const tests = region(C.tests.title(1))
    expect(tests.getByText(`Elbow servo, ${C.tests.partUnread}`)).toBeInTheDocument()
    expect(tests.queryByText(new RegExp(C.tests.hiddenPart))).toBeNull()
  })
})

describe('SimulationSidebar — a test row from its stored payload', () => {
  it('words a judged and a running test from the clock', async () => {
    vi.useFakeTimers({ toFake: ['Date'] })
    vi.setSystemTime(Date.parse('2026-11-22T10:05:00Z'))
    const failing = Array.from({ length: 3 }, () => ({
      finding_id: '66666666-6666-4666-8666-666666666666',
      rule_id: 'current_over_rating',
      part_id: PART_B,
      severity: 'critical',
      at: '2026-11-22T10:00:01Z'
    }))
    const failed = storedTest({
      last_result: {
        verdict: 'failed',
        where: 'sim',
        at: '2026-11-22T10:00:00Z',
        fingerprint: HEX,
        session_id: SESSION_ID,
        run_id: null,
        sim_run_id: null,
        failing,
        failing_count: 3,
        reason: null
      }
    })
    const running = storedTest({
      running: {
        session_id: SESSION_ID,
        run_id: null,
        started_by: SESSION_ID,
        started_at: '2026-11-22T10:04:00Z',
        expires_at: '2026-11-22T10:09:00Z',
        fingerprint: HEX,
        routed_digest: 'b'.repeat(64),
        provider: 'gazebo',
        opened_session: true,
        opened_recording: false
      }
    })
    await mount(simulation(), [
      testEntry(failed, { id: 't-failed', text: 'Failed one' }),
      testEntry(running, { id: 't-running', text: 'Running one' })
    ])
    const tests = region(C.tests.title(2))
    expect(tests.getByText(C.status.failed('5 min ago', 3))).toBeInTheDocument()
    expect(tests.getByText(C.status.running)).toBeInTheDocument()
    expect(tests.getByRole('button', { name: 'Run Running one' })).toBeDisabled()
    expect(tests.getByRole('button', { name: 'Run Running one on hardware' })).toBeDisabled()
    expect(tests.getByRole('button', { name: 'Run Failed one on hardware' })).toBeEnabled()
    expect(tests.getAllByText(C.tests.hardware)).toHaveLength(2)
  })

  it('words a running test unfinished once its mark expires, with no new read', async () => {
    vi.useFakeTimers({ toFake: ['Date', 'setInterval', 'clearInterval'] })
    vi.setSystemTime(Date.parse('2026-11-22T10:08:59Z'))
    const running = storedTest({
      running: {
        session_id: SESSION_ID,
        run_id: null,
        started_by: SESSION_ID,
        started_at: '2026-11-22T10:04:00Z',
        expires_at: '2026-11-22T10:09:00Z',
        fingerprint: HEX,
        routed_digest: 'b'.repeat(64),
        provider: 'gazebo',
        opened_session: true,
        opened_recording: false
      }
    })
    await mount(simulation(), [testEntry(running, { id: 't-running', text: 'Running one' })])
    expect(region(C.tests.title(1)).getByText(C.status.running)).toBeInTheDocument()

    vi.setSystemTime(Date.parse('2026-11-22T10:09:01Z'))
    act(() => {
      vi.advanceTimersByTime(1000)
    })

    expect(region(C.tests.title(1)).getByText(C.status.unfinished)).toBeInTheDocument()
  })
})

describe('SimulationSidebar — a test running on hardware', () => {
  it('disables both Runs while a hardware test runs, and says so', async () => {
    vi.useFakeTimers({ toFake: ['Date'] })
    vi.setSystemTime(Date.parse('2026-11-22T10:05:00Z'))
    const onHardware = storedTest({
      running: {
        session_id: SESSION_ID,
        run_id: null,
        started_by: SESSION_ID,
        started_at: '2026-11-22T10:04:00Z',
        expires_at: '2026-11-22T10:12:00Z',
        fingerprint: HEX,
        routed_digest: 'b'.repeat(64),
        provider: 'hardware',
        opened_session: false,
        opened_recording: false,
        scene_ref: null,
        where: 'hardware',
        robot_id: ROBOT_ID
      }
    })
    await mount(simulation(), [testEntry(onHardware, { text: 'Arm one' })])
    const tests = region(C.tests.title(1))
    expect(tests.getByText(C.status.onHardware.running)).toBeInTheDocument()
    expect(tests.getByRole('button', { name: 'Run Arm one' })).toBeDisabled()
    expect(tests.getByRole('button', { name: 'Run Arm one on hardware' })).toBeDisabled()
  })

  it('says a test it cannot read is unreadable and gives it no Run', async () => {
    await mount(simulation(), [testEntry({ spec: 'not a test' }, { text: 'Broken one' })])
    const tests = region(C.tests.title(1))
    expect(tests.getByText('Broken one')).toBeInTheDocument()
    expect(tests.getByText(C.tests.unreadable)).toBeInTheDocument()
    expect(tests.queryByRole('button')).toBeNull()
  })

  it('renders names as text, never as markup', async () => {
    await mount(simulation({ scenes: [scene({ name: XSS })] }), [
      testEntry(storedTest(), { text: XSS })
    ])
    expect(screen.getAllByText(XSS)).toHaveLength(2)
    expect(document.querySelector('img')).toBeNull()
  })
})

describe('SimulationSidebar — sends', () => {
  it("sends a model's Run as its id alone, then opens Live Bench and its SOL", async () => {
    await mount(simulation({ scenes: [scene({ name: 'secret rover' })] }))
    await userEvent.click(screen.getByRole('button', { name: 'Run secret rover' }))
    expect(sendBenchScene).toHaveBeenCalledExactlyOnceWith('p1', SCENE_ID, BENCH_TURN)
    expect(JSON.stringify(vi.mocked(sendBenchScene).mock.calls)).not.toMatch(/secret|rover/)
    expect(sendMessage).not.toHaveBeenCalled()
    expect(openSidebar).toHaveBeenCalledWith('bench', 'button')
    expect(onOpenBench).toHaveBeenCalledTimes(1)
  })

  it("sends a test's Run as a bench turn naming its entry id", async () => {
    await mount()
    await userEvent.click(screen.getByRole('button', { name: 'Run Elbow sweep' }))
    expect(sendMessage).toHaveBeenCalledExactlyOnceWith(
      'p1',
      `Run the test ${TEST_ID} in sim.`,
      'do',
      [],
      false,
      undefined,
      { forceConfirmation: true, surface: 'bench' }
    )
    expect(openSidebar).toHaveBeenCalledWith('bench', 'button')
    expect(onOpenBench).toHaveBeenCalledTimes(1)
  })
})

describe('SimulationSidebar — sends a test on hardware', () => {
  it("sends a test's Run on hardware as a bench turn naming its entry id, once", async () => {
    let finish!: (sent: boolean) => void
    vi.mocked(sendMessage).mockImplementationOnce(
      () => new Promise<boolean>((resolve) => (finish = resolve))
    )
    await mount()
    const run = screen.getByRole('button', { name: 'Run Elbow sweep on hardware' })
    await userEvent.click(run)
    await userEvent.click(run)
    expect(sendMessage).toHaveBeenCalledExactlyOnceWith(
      'p1',
      `Run the test ${TEST_ID} on hardware.`,
      'do',
      [],
      false,
      undefined,
      { forceConfirmation: true, surface: 'bench' }
    )
    expect(openSidebar).toHaveBeenCalledWith('bench', 'button')
    expect(onOpenBench).toHaveBeenCalledTimes(1)
    expect(screen.getByRole('button', { name: 'Run Elbow sweep' })).toBeDisabled()
    await act(async () => finish(true))
    expect(run).toBeEnabled()
  })

  it("sends a test's name in neither Run's words", async () => {
    await mount(simulation(), [testEntry(storedTest(), { text: 'secret arm' })])
    await userEvent.click(screen.getByRole('button', { name: 'Run secret arm on hardware' }))
    expect(JSON.stringify(vi.mocked(sendMessage).mock.calls)).not.toMatch(/secret|arm/)
  })
})

describe('SimulationSidebar — sends Run on Live Bench', () => {
  it('sends Run on Live Bench as a bench turn with its fixed words', async () => {
    await mount()
    await userEvent.click(screen.getByRole('button', { name: C.runOnBench }))
    expect(sendMessage).toHaveBeenCalledExactlyOnceWith(
      'p1',
      'Run a scene on Live Bench.',
      'do',
      [],
      false,
      undefined,
      { forceConfirmation: true, surface: 'bench' }
    )
    expect(sendBenchScene).not.toHaveBeenCalled()
    expect(openSidebar).toHaveBeenCalledWith('bench', 'button')
    expect(onOpenBench).toHaveBeenCalledTimes(1)
  })

  // P11-B item 8: with no simulator reachable and nothing to open, a press would spend a metered
  // turn that can do nothing; the button is disabled and the panel says why.
  it('is disabled, saying why, with no simulator installed and no scene or model', async () => {
    await mount(
      simulation({
        companion: 'not_connected',
        simulators: [
          simulator('gazebo', { installed: false, connected: false }),
          simulator('mujoco', { installed: false, connected: false })
        ],
        scenes: [],
        files: []
      })
    )
    const run = screen.getByRole('button', { name: C.runOnBench })
    expect(run).toBeDisabled()
    expect(screen.getByText(C.runOnBenchNothing)).toBeInTheDocument()
    await userEvent.click(run)
    expect(sendMessage).not.toHaveBeenCalled()
  })

  // Security review of 12e56b30 (L3): `installed: null` is "not yet answered", never "none".
  it('stays enabled while a simulator has not answered whether it is installed', async () => {
    await mount(
      simulation({
        companion: 'not_connected',
        simulators: [
          simulator('gazebo', { installed: null, connected: false }),
          simulator('mujoco', { installed: false, connected: false })
        ],
        scenes: [],
        files: []
      })
    )
    expect(screen.getByRole('button', { name: C.runOnBench })).toBeEnabled()
    expect(screen.queryByText(C.runOnBenchNothing)).toBeNull()
  })

  it('stays enabled with a scene file but no simulator answering yet', async () => {
    await mount(simulation({ companion: 'timed_out', simulators: [], scenes: [] }))
    expect(screen.getByRole('button', { name: C.runOnBench })).toBeEnabled()
    expect(screen.queryByText(C.runOnBenchNothing)).toBeNull()
  })

  it('takes one press at a time while a send is on its way', async () => {
    let finish!: (sent: boolean) => void
    vi.mocked(sendMessage).mockImplementationOnce(
      () => new Promise<boolean>((resolve) => (finish = resolve))
    )
    await mount()
    const run = screen.getByRole('button', { name: C.runOnBench })
    await userEvent.click(run)
    expect(run).toBeDisabled()
    await userEvent.click(run)
    expect(sendMessage).toHaveBeenCalledTimes(1)
    await act(async () => finish(true))
    expect(run).toBeEnabled()
  })
})
