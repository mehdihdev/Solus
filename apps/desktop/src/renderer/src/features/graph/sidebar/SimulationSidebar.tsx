// The Simulation node's panel (SOLUSDEV-330 P9, spec 1.12 and 1.13; simulation.md "The
// Simulation node"). Sections in order: the person's simulators, the scene files in their sim
// folders (text only, no Run), the project's simulation models (Run sends the node's id alone),
// the project's tests (from `.solus` › Tests as the Workspace already loads them) and Run on
// Live Bench. Every Run is a bench turn (Do, forced confirmation) whose words Solus writes, and
// opens Live Bench with its SOL. Names are React text only; a part the viewer's snapshot does
// not hold reads `a part you cannot see`.
import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import { Button } from '../../../components/ui/Button'
import { Mono } from '../../../components/ui/Mono'
import { Spinner } from '../../../components/ui/Spinner'
import type { Entity, SolusEntry } from '../../../lib/api/resources'
import { useWindowClock } from '../../bench/windows/benchWindowData'
import { openSidebar } from '../../sol/sidebar/sidebarActions'
import { sendBenchScene, sendBenchTyped, surfaceSettings } from '../../sol/solCardTurns'
import {
  decodeStoredTest,
  getBenchSimulation,
  isTestRunning,
  partWords,
  testStatus,
  type BenchSimulation,
  type SceneRow,
  type SimulatorRow,
  type StoredTestRow,
  type TestWhere
} from './simulationApi'
import type { SolusStatus } from '../useSolusConfig'
import { SIMULATION_COPY as COPY } from './simulationCopy.constants'
import './simulationSidebar.css'

export type NamesStatus = 'loading' | 'ready' | 'unread'

export interface SimulationSidebarProps {
  projectId: string
  /** `.solus` › Tests as the Workspace loads them: the panel reads no route for tests. */
  tests: readonly SolusEntry[]
  /** Whether `.solus` answered: `tests` is empty while loading or after a failed read. The
   *  Workspace always says (`simulationPanel`); absent reads as answered. */
  testsStatus?: SolusStatus
  /** The Workspace's own scoped snapshot: where a part's name comes from. */
  entities: readonly Entity[]
  /** Whether the real snapshot answered in full: until then a missing name is not "hidden".
   *  The Workspace always says; absent reads as answered. */
  namesStatus?: NamesStatus
  /** Opens Live Bench, where SOL does what a Run asks. */
  onOpenBench?: () => void
}

/** Solus-written turn words (1.12): a test by the entry id Solus wrote, never by its name. */
const RUN_ON_BENCH_PROMPT = 'Run a scene on Live Bench.'
const testRunPrompt = (entryId: string): string => `Run the test ${entryId} in sim.`
const testHardwarePrompt = (entryId: string): string => `Run the test ${entryId} on hardware.`
type TestRunHandler = (entryId: string, where: TestWhere) => void

type Read =
  | { status: 'loading' }
  | { status: 'ready'; data: BenchSimulation }
  | { status: 'error'; message: string }

/** One read per mount; set only from the promise (react-hooks/set-state-in-effect). */
function useBenchSimulation(projectId: string): Read {
  const [read, setRead] = useState<Read>({ status: 'loading' })
  useEffect(() => {
    let live = true
    getBenchSimulation(projectId).then(
      (data) => {
        if (live) setRead({ status: 'ready', data })
      },
      (error: unknown) => {
        if (live) setRead({ status: 'error', message: error instanceof Error ? error.message : '' })
      }
    )
    return () => {
      live = false
    }
  }, [projectId])
  return read
}

/** One press at a time; each send then opens Live Bench and its docked SOL, where it is read. */
function useBenchSend(onOpenBench?: () => void): {
  sending: boolean
  run: (send: () => Promise<boolean>) => void
} {
  const busy = useRef(false)
  const [sending, setSending] = useState(false)
  const run = useCallback(
    (send: () => Promise<boolean>) => {
      if (busy.current) return
      busy.current = true
      setSending(true)
      // Each send waits behind a live turn (never dropped); a failed one says so in the thread.
      void send()
        .catch(() => false)
        .finally(() => {
          busy.current = false
          setSending(false)
        })
      openSidebar('bench', 'button')
      onOpenBench?.()
    },
    [onOpenBench]
  )
  return { sending, run }
}

/** The Section look of the robot panel, copied (it is private to `RobotSidebar.tsx`). */
function Section({
  label,
  chip,
  children
}: {
  label: string
  chip?: string
  children: ReactNode
}): React.JSX.Element {
  return (
    <section className="sim-sec" aria-label={label}>
      <h3>
        {label}
        {chip && <Mono className="sim-chip">{chip}</Mono>}
      </h3>
      {children}
    </section>
  )
}

interface RunState {
  /** The read answered and this API has a local runner. */
  canRun: boolean
  /** The read answered that it has none: every Run says so. */
  hosted: boolean
  sending: boolean
}

function RunButton({
  name,
  state,
  disabled = false,
  label = COPY.scenes.run,
  ariaLabel = `Run ${name}`,
  hint = true,
  onClick
}: {
  name: string
  state: RunState
  disabled?: boolean
  label?: string
  ariaLabel?: string
  /** Whether this button carries the hosted line (one per row). */
  hint?: boolean
  onClick: () => void
}): React.JSX.Element {
  return (
    <span className="sim-run">
      <Button
        kind="soft"
        size="sm"
        aria-label={ariaLabel}
        disabled={disabled || !state.canRun || state.sending}
        onClick={onClick}
      >
        {label}
      </Button>
      {hint && state.hosted && <small>{COPY.hosted}</small>}
    </span>
  )
}

const simulatorName = (provider: string): string => COPY.providers[provider] ?? provider

/** A row's words: one this Solus runs itself reads `on this Solus`, and only when installed. */
function simulatorLine(row: SimulatorRow): string | null {
  const name = simulatorName(row.provider)
  if (row.onServer) return row.installed === true ? COPY.simulators.thisSolus(name) : null
  if (row.installed === true) return COPY.simulators.yours(name, row.version)
  return row.installed === false ? COPY.simulators.notInstalled(name) : name
}

const COMPANION_LINE: Readonly<Record<BenchSimulation['companion'], string>> = {
  connected: COPY.simulators.setup,
  not_connected: COPY.simulators.noCompanion,
  timed_out: COPY.simulators.timedOut
}

function Simulators({ data }: { data: BenchSimulation }): React.JSX.Element {
  const rows = data.simulators.flatMap((row) => {
    const line = simulatorLine(row)
    return line ? [{ row, line }] : []
  })
  return (
    <Section label={COPY.simulators.title} chip={COPY.simulators.chip}>
      {rows.length > 0 && (
        <ul className="sim-rows">
          {rows.map(({ row, line }) => (
            <li key={row.provider}>
              <span>{line}</span>
              {row.installed === null && row.reason && <small>{row.reason}</small>}
            </li>
          ))}
        </ul>
      )}
      <p className="sim-note">{COMPANION_LINE[data.companion]}</p>
    </Section>
  )
}

function SceneFiles({ data }: { data: BenchSimulation }): React.JSX.Element {
  const { files } = COPY
  return (
    <Section label={files.title(data.files.length + data.filesMore)}>
      <p className="sim-note">{files.sync}</p>
      {data.files.length > 0 && (
        <ul className="sim-rows">
          {data.files.map((file, index) => (
            <li key={`${file.provider}:${file.ref}:${index}`}>
              {/* A file name as it is on disk: Mono uppercases by default (P9 item 12). */}
              <Mono className="sim-ref" style={{ textTransform: 'none' }}>
                {file.ref}
              </Mono>
              <small>{simulatorName(file.provider)}</small>
            </li>
          ))}
        </ul>
      )}
      {data.filesMore > 0 && <p className="sim-note">{files.more(data.filesMore)}</p>}
      {data.filesDropped > 0 && <p className="sim-note">{files.dropped(data.filesDropped)}</p>}
      {data.files.length > 0 && <p className="sim-note">{files.hint}</p>}
    </Section>
  )
}

function SimulationModels({
  data,
  state,
  onRun
}: {
  data: BenchSimulation
  state: RunState
  onRun: (scene: SceneRow) => void
}): React.JSX.Element {
  const { scenes } = COPY
  return (
    <Section label={scenes.title(data.scenes.length + data.scenesMore)}>
      {data.scenes.length === 0 ? (
        <p className="sim-note">{scenes.empty}</p>
      ) : (
        <ul className="sim-rows">
          {data.scenes.map((scene) => (
            <li key={scene.id}>
              <span className="sim-row-text">
                <b>{scene.name}</b>
                <small>{scenes.line(scene.parts, scene.joints)}</small>
              </span>
              <RunButton name={scene.name} state={state} onClick={() => onRun(scene)} />
            </li>
          ))}
        </ul>
      )}
      {data.scenesMore > 0 && <p className="sim-note">{scenes.more(data.scenesMore)}</p>}
    </Section>
  )
}

/** The words for a part the snapshot does not hold, by how far the snapshot is read. */
const MISSING_PART: Readonly<Record<NamesStatus, string>> = {
  ready: COPY.tests.hiddenPart,
  loading: COPY.tests.partLoading,
  unread: COPY.tests.partUnread
}

interface PartNames {
  names: ReadonlyMap<string, string>
  missing: string
}

function TestRow({
  row,
  parts,
  now,
  state,
  onRun
}: {
  row: StoredTestRow
  parts: PartNames
  now: number
  state: RunState
  onRun: TestRunHandler
}): React.JSX.Element {
  const running = isTestRunning(row, now)
  return (
    <li>
      <span className="sim-row-text">
        <b>{row.name}</b>
        <small>{partWords(row.partIds, parts.names, parts.missing).join(', ')}</small>
        <small>{COPY.tests.rules(row.rules.length)}</small>
        <small>{testStatus(row, now)}</small>
        <small>{COPY.tests.hardware}</small>
      </span>
      {/* The two Runs stack in one column, so the row's text keeps its width. */}
      <span className="sim-run">
        <RunButton
          name={row.name}
          state={state}
          disabled={running}
          onClick={() => onRun(row.entryId, 'sim')}
        />
        <RunButton
          name={row.name}
          state={state}
          disabled={running}
          label={COPY.tests.runHardware}
          ariaLabel={`Run ${row.name} on hardware`}
          hint={false}
          onClick={() => onRun(row.entryId, 'hardware')}
        />
      </span>
    </li>
  )
}

/** `.solus` not answered: its tests are not read, which is not "no test". */
const TESTS_UNREAD: Readonly<Record<Exclude<SolusStatus, 'ready'>, string>> = {
  loading: COPY.tests.loading,
  offline: COPY.tests.offline
}

function Tests({
  tests,
  status,
  parts,
  state,
  onRun
}: {
  tests: readonly SolusEntry[]
  status: SolusStatus
  parts: PartNames
  state: RunState
  onRun: TestRunHandler
}): React.JSX.Element {
  // A clock moved once a second (no clock read while rendering): a running mark expires on time.
  const now = useWindowClock()
  if (status !== 'ready')
    return (
      <Section label={COPY.tests.label}>
        <p className="sim-note">{TESTS_UNREAD[status]}</p>
      </Section>
    )
  return (
    <Section label={COPY.tests.title(tests.length)}>
      {tests.length === 0 ? (
        <p className="sim-note">{COPY.tests.empty}</p>
      ) : (
        <ul className="sim-rows">
          {tests.map((entry) => {
            const row = decodeStoredTest(entry)
            return row ? (
              <TestRow
                key={entry.id}
                row={row}
                parts={parts}
                now={now}
                state={state}
                onRun={onRun}
              />
            ) : (
              <li key={entry.id}>
                <span className="sim-row-text">
                  <b>{entry.text ?? ''}</b>
                  <small>{COPY.tests.unreadable}</small>
                </span>
              </li>
            )
          })}
        </ul>
      )}
    </Section>
  )
}

/** Every simulator answers not installed (this computer or this Solus; `null`, not yet answered,
 *  is never "none") and there is no scene file, no simulation model and no world: a press would
 *  spend a turn that can do nothing. */
function nothingToRun(data: BenchSimulation): boolean {
  const simulator = data.simulators.some((row) => row.installed !== false)
  const scene = data.files.length + data.filesMore + data.scenes.length + data.scenesMore > 0
  return !simulator && !scene && data.ownedWorld === null
}

function RunOnBench({
  read,
  state,
  onRun
}: {
  read: Read
  state: RunState
  onRun: () => void
}): React.JSX.Element {
  const world = read.status === 'ready' ? read.data.ownedWorld : null
  const nothing = read.status === 'ready' && nothingToRun(read.data)
  return (
    <Section label={COPY.runOnBench}>
      <div>
        <Button
          kind="primary"
          size="sm"
          disabled={!state.canRun || state.sending || nothing}
          onClick={onRun}
        >
          {COPY.runOnBench}
        </Button>
      </div>
      <p className="sim-note">{COPY.runOnBenchSub}</p>
      {nothing && <p className="sim-note">{COPY.runOnBenchNothing}</p>}
      {state.hosted && <p className="sim-note">{COPY.hosted}</p>}
      {world && !world.yours && <p className="sim-note">{COPY.worldRunning}</p>}
    </Section>
  )
}

/** What the read says, between the panel's head and its tests. */
function ReadSections({
  read,
  state,
  onRunScene
}: {
  read: Read
  state: RunState
  onRunScene: (scene: SceneRow) => void
}): React.JSX.Element {
  if (read.status === 'loading')
    return (
      <div className="sim-sec">
        <Spinner />
      </div>
    )
  if (read.status === 'error')
    return (
      <p className="sim-sec sim-note" role="alert">
        {read.message}
      </p>
    )
  return (
    <>
      <Simulators data={read.data} />
      <SceneFiles data={read.data} />
      <SimulationModels data={read.data} state={state} onRun={onRunScene} />
    </>
  )
}

export function SimulationSidebar({
  projectId,
  tests,
  testsStatus = 'ready',
  entities,
  namesStatus = 'ready',
  onOpenBench
}: SimulationSidebarProps): React.JSX.Element {
  const read = useBenchSimulation(projectId)
  const { sending, run } = useBenchSend(onOpenBench)
  const parts = useMemo<PartNames>(
    () => ({
      names: new Map(entities.map((e) => [e.id, e.name])),
      missing: MISSING_PART[namesStatus]
    }),
    [entities, namesStatus]
  )
  const runner = read.status === 'ready' ? read.data.runner : null
  const state: RunState = { canRun: runner === true, hosted: runner === false, sending }
  const settings = surfaceSettings('bench', 'do')
  return (
    <div className="sim-panel">
      <div className="sim-panel-head">
        <h2>{COPY.title}</h2>
        <p>{COPY.sub}</p>
      </div>
      <ReadSections
        read={read}
        state={state}
        onRunScene={(scene) => run(() => sendBenchScene(projectId, scene.id, settings))}
      />
      <Tests
        tests={tests}
        status={testsStatus}
        parts={parts}
        state={state}
        onRun={(entryId, where) => {
          const words = where === 'hardware' ? testHardwarePrompt(entryId) : testRunPrompt(entryId)
          run(() => sendBenchTyped(projectId, words, settings))
        }}
      />
      <RunOnBench
        read={read}
        state={state}
        onRun={() => run(() => sendBenchTyped(projectId, RUN_ON_BENCH_PROMPT, settings))}
      />
    </div>
  )
}
