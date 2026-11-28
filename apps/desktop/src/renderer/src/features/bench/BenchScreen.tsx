/**
 * The Live Bench screen (docs/wireflows/live-bench.md): one column of the header, the window grid
 * (or a recorded session) and the sessions bar. A thin composition: the hooks read and act, the
 * children draw. The screen detects nothing: a state it shows is one that was read.
 */
import {
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type Dispatch,
  type RefObject,
  type SetStateAction
} from 'react'
import { Icons } from '../../components/ui/icons.constants'
import type { BenchSession } from '../../lib/api/resources'
import { useAuthStore } from '../../store/authStore'
import { useWorkspaceStore } from '../../store/workspaceStore'
import { useSolSidebarStore } from '../sol/sidebar/solSidebarStore'
import { useSolChat } from '../sol/useSolChat'
import { ScreenEmptyState } from '../workspace/ScreenEmptyState'
import type { MainScreen } from '../workspace/shellStore'
import { withOwnRecording } from './actions/benchOwnRecording'
import { BenchRunView } from './actions/BenchRunView'
import { BenchTakeOffConfirm } from './actions/BenchTakeOffConfirm'
import { benchOpenFor, useBenchAdd, type BenchAdd } from './actions/useBenchAdd'
import { useBenchHandoffs, type BenchHandoffs } from './actions/useBenchHandoffs'
import { useBenchRecording, type BenchRecording } from './actions/useBenchRecording'
import { useBenchRefusals, type BenchRefusals } from './actions/useBenchRefusals'
import { useBenchTakeOff, type BenchTakeOff } from './actions/useBenchTakeOff'
import { BenchAddMenu } from './addmenu/BenchAddMenu'
import { BenchRestartConfirm } from './addmenu/BenchRestartConfirm'
import { useBenchAddSources, type BenchAddSources } from './addmenu/useBenchAddSources'
import { BenchRealtimeContext, useBenchRealtime, type BenchRealtimeData } from './BenchRealtime'
import { BENCH_COPY } from './benchCopy.constants'
import type { BenchItem, BenchPart, DerivedWindow, PartView } from './benchScreen.types'
import { linkRows, type BenchLinkRow } from './data/benchLinkRows'
import { benchPartFreshness } from './data/benchPartFreshness'
import { benchSampleRing, useBenchRingVersion } from './data/benchSampleRing'
import { connectionOpen, sessionCarries } from './data/benchSessionStart'
import { useBenchChecks, type BenchChecks } from './data/useBenchChecks'
import { useBenchSessionOverlay, type BenchSessionOverlay } from './data/useBenchSessionOverlay'
import {
  partViewsSignature,
  useBenchPartViews,
  type BenchPartViews
} from './data/useBenchPartViews'
import { useBenchFindingFocusStore } from './findings/benchFindingFocusStore'
import {
  useBenchFindings,
  type BenchFindingsResult,
  type BenchFindingsStatus
} from './findings/useBenchFindings'
import { BenchHeaderBar, type BenchHeaderMessage } from './header/BenchHeaderBar'
import { routineRobots } from './header/routineRobots'
import { benchParts } from './layout/benchBoardModel'
import { layoutBenchWindows } from './layout/benchGridLayout'
import {
  parseBenchLayout,
  useBenchLayoutStore,
  type BenchLayoutState
} from './layout/benchLayoutStore'
import { useAdoptSolSessions } from './layout/useAdoptSolSessions'
import { useFeedLookStatus } from './looks/lookStatusStore'
import { useBenchCameraFeed } from './media/useBenchCameraFeed'
import { BenchWindowGrid } from './panels/BenchWindowGrid'
import { rawChannelRows } from './panels/benchPanelRows'
import { RECORDING_ACCEPT } from './recordings/recordingApi'
import { RecordingUploadChip } from './recordings/RecordingUploadChip'
import { useRecordingImport, type RecordingImport } from './recordings/useRecordingImport'
import { isConvertedRun, useRecordingFileName } from './recordings/useRecordingTopics'
import { RobotLeftovers } from './robotlink/RobotLeftovers'
import { RoutineStop } from './RoutineStop'
import type { RunSummary } from './runs/runsApi'
import { useSceneDeviceIds } from './scene/sceneDeviceIds'
import { useBenchTwin, type BenchTwin } from './twin/useBenchTwin'
import { useOpenedSessionFindings } from './sessions/openedSessionFindings'
import { BenchSessionsBar } from './sessionsbar/BenchSessionsBar'
import { SessionImportForm } from './sessionsbar/SessionImportForm'
import { useBenchNotices } from './sol/useBenchNotices'
import { useBenchSessionRead } from './useActiveBenchSessions'
import { useExternalBenchDevices } from './useExternalBenchDevices'
import type { ActuatorsGroupHandle } from './windows/ActuatorsGroupWindow'
import './bench.css'
import './benchScreen.css'

export interface BenchScreenProps {
  onNavigate?: (screen: MainScreen) => void
  /** "Onboard new hardware", the add menu's last row: opens the Hardware page. */
  onAddHardware?: () => void
}

type BenchModel = Pick<BenchLayoutState, 'model' | 'full' | 'saveFailed'>
/** What the bench reads as until the window model is open on this project. */
const NO_BENCH: BenchModel = { model: parseBenchLayout(null), full: false, saveFailed: false }
const COPY = BENCH_COPY.header
/** A dead session (active, its link down) is not an open connection. */
const isOpen = connectionOpen
const noteDerived = (kind: DerivedWindow): void =>
  useBenchLayoutStore.getState().noteDerived(kind, Date.now())

const NO_PROJECT = (
  <div style={{ flex: 1, display: 'flex', minWidth: 0, minHeight: 0 }}>
    <ScreenEmptyState
      icon={<Icons.bench size={30} />}
      title={BENCH_COPY.noProject.title}
      body={BENCH_COPY.noProject.body}
      status={BENCH_COPY.noProject.status}
    />
  </div>
)

/** This person's bench of this project. A bench of another project or account leaves nothing
 *  behind: the ring and the finding tags start afresh. */
function useBenchModel(projectId: string): BenchModel {
  const email = useAuthStore((state) => state.user?.email)
  useEffect(() => {
    const before = useBenchLayoutStore.getState().scope
    useBenchLayoutStore.getState().open({ email, projectId })
    if (before === null || before === useBenchLayoutStore.getState().scope) return
    benchSampleRing.reset()
    useBenchFindingFocusStore.getState().resetScope()
  }, [email, projectId])
  const store = useBenchLayoutStore()
  return benchOpenFor(store.scope, projectId) ? store : NO_BENCH
}

/** Every read of the screen: sessions, the one realtime source, part views, checks, findings. */
function useBenchData(projectId: string, items: BenchItem[]): BenchData {
  // The list is read every five seconds: what this screen started and stopped is laid over it.
  // The list shown (`sessions`) is the last good read, kept while reads fail (decision 35) and
  // across a leave of the page: everything drawn reads it, and so do take-off and Record's pick.
  // What is known now (`known`, `read`) leaves out a list that is stale or not read in this
  // mount yet: Add's start plan and the camera host read it, and the recording follower and the
  // own start's "left out" wait for a list read here (`listRead`; round 3, R6 ruling 1).
  const list = useBenchSessionRead(projectId, true)
  const overlay = useBenchSessionOverlay(projectId, list.sessions, list.stale, list.readHere)
  const { sessions } = overlay
  const listStale = list.stale && list.readAt !== null ? { readAt: list.readAt } : null
  const listRead = { readHere: list.readHere, listed: list.readHere && list.sessions !== null }
  // The devices a scene-model twin is bound to are read by the one realtime source, with the
  // external producers' devices: the scene polls nothing itself (Appendix B).
  const external = useExternalBenchDevices(projectId, true)
  const scene = useSceneDeviceIds()
  const extraDeviceIds = useMemo(() => [...new Set([...external, ...scene])], [external, scene])
  const realtime = useBenchRealtime(projectId, sessions, undefined, { extraDeviceIds })
  useAdoptSolSessions(sessions)
  useFeedLookStatus(sessions)
  const partViews = useBenchPartViews(projectId, partViewsSignature(sessions))
  const { views } = partViews
  // A part keeps its window kind while the ring holds the signals its view no longer lists.
  const parts = useMemo(
    () => benchParts({ items }, views, sessions ?? [], benchSampleRing.signals).parts,
    [items, views, sessions]
  )
  const findings = useBenchFindings(projectId, parts, items)
  const twin = useBenchTwin(projectId, items, parts, partViews.loaded)
  // The sessions that carry something on the bench: the only connections the bench speaks of.
  const carried = useMemo(() => {
    const onBench = new Set(parts.map((part) => part.partId))
    const listed = new Set(items.filter((item) => item.kind === 'session').map((item) => item.id))
    const carries = (session: BenchSession): boolean =>
      listed.has(session.id) || sessionCarries(session, views).some((id) => onBench.has(id))
    return (sessions ?? []).filter(carries)
  }, [sessions, views, items, parts])
  // Every live session is read; a failed read is told only of the bench's own (Data check).
  const checks = useBenchChecks(projectId, sessions, carried)
  const links = useMemo(() => linkRows(carried), [carried])
  // Raw channels lists the devices of the bench's own connections, not every device the person
  // can see (a session started elsewhere, an external producer).
  const carriedDevices = useMemo(
    () => new Set(carried.flatMap((session) => session.device_ids ?? [])),
    [carried]
  )
  const rawDevices = realtime.devices.filter((device) => carriedDevices.has(device.device_id))
  const reads = { sessions, overlay, listStale, listRead, realtime, partViews, checks, findings }
  return { ...reads, parts, carried, links, rawDevices, twin }
}

/** What the screen shows: the live bench or a recorded session, and the add menu. */
function useBenchUi(): BenchUi {
  const [run, setRun] = useState<RunSummary | null>(null)
  const [menuOpen, setMenuOpen] = useState(false)
  const [imports, setImports] = useState(0)
  const addRef = useRef<HTMLButtonElement>(null)
  // The recording file input lives outside the add menu: the menu closes on its Open.
  const fileRef = useRef<HTMLInputElement>(null)
  const noteImport = (): void => setImports((count) => count + 1)
  const openRun = (next: RunSummary): void => {
    setMenuOpen(false)
    setRun(next)
  }
  return { run, setRun, menuOpen, setMenuOpen, imports, noteImport, addRef, fileRef, openRun }
}

interface BenchData {
  sessions: BenchSession[] | null
  overlay: BenchSessionOverlay
  listStale: { readAt: number } | null
  listRead: { readHere: boolean; listed: boolean }
  realtime: BenchRealtimeData
  partViews: BenchPartViews
  checks: BenchChecks
  findings: BenchFindingsResult
  parts: BenchPart[]
  carried: BenchSession[]
  links: BenchLinkRow[]
  rawDevices: BenchRealtimeData['devices']
  twin: BenchTwin
}

interface BenchUi {
  run: RunSummary | null
  setRun: Dispatch<SetStateAction<RunSummary | null>>
  menuOpen: boolean
  setMenuOpen: Dispatch<SetStateAction<boolean>>
  imports: number
  noteImport: () => void
  addRef: RefObject<HTMLButtonElement | null>
  fileRef: RefObject<HTMLInputElement | null>
  openRun: (next: RunSummary) => void
}

/** How many SOL turns on the bench have ended. A turn may have started or stopped something (a
 *  session, a recording): the part views are read again, and so is the sessions bar. */
function useBenchTurnsEnded(projectId: string, refetchViews: () => void): number {
  const { streaming } = useSolChat(projectId, 'bench')
  // Counted while rendering (not in an effect); the effect only reads the views again.
  const [turns, setTurns] = useState({ streaming, ended: 0 })
  if (turns.streaming !== streaming) {
    setTurns({ streaming, ended: turns.ended + (turns.streaming && !streaming ? 1 : 0) })
  }
  const { ended } = turns
  const reread = useRef(ended)
  useEffect(() => {
    if (reread.current === ended) return
    reread.current = ended
    refetchViews()
  }, [ended, refetchViews])
  return ended
}

/** The four action hooks, the shell's hand-offs and what the bench tells SOL. */
function useBenchActions(
  projectId: string,
  items: BenchItem[],
  data: BenchData,
  ui: BenchUi
): BenchActions {
  const { views, refetch: refetchViews } = data.partViews
  const { noteStarted, noteStopped } = data.overlay
  const { cadNames } = data.twin
  const shared = { projectId, views, sessions: data.sessions, refetchViews, cadNames }
  const sources = useBenchAddSources(projectId, ui.menuOpen || ui.run !== null, views)
  const adding = useBenchAdd({
    ...shared,
    known: data.overlay.known,
    headlines: sources.headlines,
    onStarted: noteStarted,
    onStopped: noteStopped
  })
  const [stopped, setStopped] = useState<string | null>(null)
  const partIds = useMemo(() => data.parts.map((part) => part.partId), [data.parts])
  const onStopped = (run: RunSummary): void => setStopped(run.id)
  const recording = useBenchRecording({
    projectId,
    sessions: data.sessions,
    stale: data.listStale !== null,
    ...data.listRead,
    refetchViews,
    partIds,
    onStopped
  })
  // The take-off asks from this screen's own recording at once: its start, laid over the list.
  const { own } = recording
  const recorded = useMemo(() => withOwnRecording(data.sessions, own), [data.sessions, own])
  const takeOff = useBenchTakeOff({
    ...shared,
    sessions: recorded,
    onRunStopped: recording.noteStopped,
    onSessionStopped: noteStopped
  })
  // A refusal answers the person's last act: the next act, or a newer line, takes its place.
  const { failed } = data.partViews
  const standing = { failed, blocked: data.realtime.blocked }
  const importing = useRecordingImport({ projectId, onDone: ui.openRun, onImported: ui.noteImport })
  const refusals = useBenchRefusals([adding, takeOff, recording, importing], standing)
  // An add closes the menu; the "added" notice waits for the start of the add to end.
  const [starts, setStarts] = useState(0)
  const add: BenchAdd['add'] = (input, via) => {
    refusals.clear()
    if (ui.menuOpen) ui.addRef.current?.focus()
    ui.setMenuOpen(false)
    setStarts((count) => count + 1)
    return adding.add(input, via).finally(() => setStarts((count) => count - 1))
  }
  // "Connect a device…" can only be answered on the live bench: a recorded session on show is
  // left first, so the menu never waits unseen and opens later by itself.
  const openAddMenu = refusals.acting((): void => {
    ui.setRun(null)
    ui.setMenuOpen(true)
  })
  // The findings list can be drawn in the live view, whatever is on the bench: a finding SOL
  // cited opens on an empty bench too.
  const handoffs = useBenchHandoffs({ projectId, add, openAddMenu, listShown: ui.run === null })
  useBenchNotices(projectId, {
    model: useMemo(() => ({ items }), [items]),
    findings: data.findings.findings,
    sessions: data.sessions,
    parts: data.parts,
    sidebarOpen: useSolSidebarStore((state) => state.open),
    events: useMemo(() => ({ stopped, opened: ui.run?.id ?? null }), [stopped, ui.run]),
    starting: starts > 0 || adding.restart !== null,
    // The first completed findings read is the bench as it was found: none of it is news.
    findingsSettled:
      data.partViews.loaded && data.sessions !== null && data.findings.status === 'ready',
    // A part's first read is one issued after it joined: a read held from before is not.
    findingsIssuedAt: data.findings.issuedAt
  })
  const turns = useBenchTurnsEnded(projectId, refetchViews)
  return { sources, adding, add, recording, takeOff, handoffs, turns, refusals, importing }
}

interface BenchActions {
  sources: BenchAddSources
  adding: BenchAdd
  add: BenchAdd['add']
  recording: BenchRecording
  takeOff: BenchTakeOff
  handoffs: BenchHandoffs
  turns: number
  refusals: BenchRefusals
  importing: RecordingImport
}

interface BenchJump {
  column: RefObject<HTMLDivElement | null>
  actuatorsRef: RefObject<ActuatorsGroupHandle | null>
  showPart: (partId: string | undefined) => void
  onChoose: (partIds: string[]) => void
  onJump: (findingId: string) => void
}

/** Where a tag click and a picker row land (live-bench.md §4, §10): the part's window is scrolled
 *  into view, its header takes the focus and, in the Actuators window, its tile is ringed. */
function useBenchJump(data: BenchData): BenchJump {
  const column = useRef<HTMLDivElement>(null)
  const actuatorsRef = useRef<ActuatorsGroupHandle>(null)
  const reveal = (frame: HTMLElement): void => {
    const calm = window.matchMedia?.('(prefers-reduced-motion: reduce)').matches ?? false
    frame.scrollIntoView({ behavior: calm ? 'auto' : 'smooth', block: 'nearest' })
    frame.querySelector<HTMLElement>('.bench-window__header')?.focus({ preventScroll: true })
  }
  const showPart = (partId: string | undefined): void => {
    const frames = [...(column.current?.querySelectorAll<HTMLElement>('[data-bench-part]') ?? [])]
    const frame = frames.find((el) => partId && el.dataset.benchPart?.split(' ').includes(partId))
    if (!frame || !partId) return
    actuatorsRef.current?.focusPart(partId)
    reveal(frame)
  }
  // A picker row that reaches no part (a `cad` item's) lands on the Digital twin window.
  const onChoose = (partIds: string[]): void => {
    const twin = column.current?.querySelector<HTMLElement>('[data-bench-twin]')
    if (partIds.length > 0) showPart(partIds[0])
    else if (twin) reveal(twin)
  }
  const onJump = (findingId: string): void => {
    const finding = data.findings.findings.find((entry) => entry.id === findingId)
    // The window it lands on shows this tag, even past its first three (FindingTagStrip).
    useBenchFindingFocusStore.getState().focus(findingId)
    showPart(finding?.subjects.find((id) => data.parts.some((part) => part.partId === id)))
  }
  // A tag in SOL's finding chip asks through the focus store: the same jump, each time `seq`
  // moves. A jump asked before this bench was drawn moves nothing.
  const asked = useBenchFindingFocusStore((state) => state.jump)
  const seen = useRef(asked?.seq ?? 0)
  const jumpTo = useRef(onJump)
  useLayoutEffect(() => {
    jumpTo.current = onJump
  })
  useEffect(() => {
    const seq = asked?.seq ?? 0
    const newer = seq > seen.current
    seen.current = seq
    if (newer && asked !== null) jumpTo.current(asked.id)
  }, [asked])
  return { column, actuatorsRef, showPart, onChoose, onJump }
}

interface BenchProps {
  projectId: string
  bench: BenchModel
  data: BenchData
  ui: BenchUi
  on: BenchActions
  jump: BenchJump
  onOnboard?: () => void
  onNavigate?: (screen: MainScreen) => void
}

/**
 * How the findings read stands for the header and the grid. It is still loading while the parts
 * it is read for are not known yet: the bench's list may hold a finding it has not read.
 */
function findingsStatus({ bench, data }: BenchProps): BenchFindingsStatus {
  const { loaded, failed } = data.partViews
  const partsPending = bench.model.items.length > 0 && !loaded && !failed
  return partsPending ? 'loading' : data.findings.status
}

/** The session list kept on screen while stale, counted from its last good read (decision 35);
 *  said only with something on the bench. */
function staleLine({ bench, data }: BenchProps): BenchHeaderMessage | null {
  if (data.listStale === null || bench.model.items.length === 0) return null
  const age = Math.max(0, data.realtime.clock - data.listStale.readAt)
  return { text: COPY.stale(age), spoken: COPY.staleSpoken, tone: 'status' }
}

/** A recording of the person's own that ended without their stop says so, until their next act;
 *  never on an empty bench, which is one add button. */
function endedLine({ bench, on }: BenchProps): BenchHeaderMessage | null {
  const { ended } = on.recording
  return ended === null || bench.model.items.length === 0 ? null : { text: ended, tone: 'status' }
}

/**
 * The one line of the header's slot: a refusal first, then the blocked stream, a recording that
 * ended by itself, the stale session list, a failed part read, the save lines, reconnecting.
 * A refusal is the answer to the person's last act and no more: `useBenchRefusals` drops it at
 * their next act and when the failed-read or the blocked line arrives after it.
 */
function headerMessage(props: BenchProps): BenchHeaderMessage | null {
  const { bench, data, on } = props
  const refused = on.refusals.text
  const retry = { label: COPY.retry, onClick: data.partViews.refetch }
  if (refused !== null) return { text: refused, tone: 'error' }
  if (data.realtime.blocked) return { text: COPY.blocked, tone: 'error' }
  const said = endedLine(props) ?? staleLine(props)
  if (said !== null) return said
  if (data.partViews.failed) return { text: COPY.loadFailed, tone: 'error', action: retry }
  if (bench.full) return { text: COPY.full, tone: 'status' }
  if (bench.saveFailed) return { text: COPY.saveFailed, tone: 'status' }
  const waiting = data.carried.some(isOpen) && !data.realtime.ready
  return waiting ? { text: COPY.reconnecting, tone: 'status' } : null
}

/**
 * The ended line counts as seen only once the slot draws it: not while a refusal or the blocked
 * line holds the slot, and not in the run view, whose header has no slot.
 */
function useEndedLineDrawn(
  { ui, on, bench }: BenchProps,
  message: BenchHeaderMessage | null
): void {
  const { ended, markEndedSeen } = on.recording
  // On an empty bench the line is not said; the empty bench is what the person saw, so their next
  // act takes the line rather than leaving it for a part added later.
  const unsaid = bench.model.items.length === 0 && message === null
  const drawn = ui.run === null && ended !== null && (message?.text === ended || unsaid)
  // At the commit that draws it: an act right after it already sees the line as shown.
  useLayoutEffect(() => {
    if (drawn) markEndedSeen()
  }, [drawn, markEndedSeen])
}

function BenchHeader(props: BenchProps): React.JSX.Element {
  const { projectId, bench, data, ui, on, jump } = props
  // V9: how many findings the opened session holds that this reader may see, from the session
  // view's own read of its detail. Absent while unread or when the read failed: no chip is drawn.
  const runId = ui.run?.id ?? null
  const runFindings = useOpenedSessionFindings((s) =>
    runId === null ? undefined : s.countOf(runId)
  )
  // P6: a converted recording reads `File · <name>` once the session view's topics read answered.
  const runFile = useRecordingFileName(isConvertedRun(ui.run) ? runId : null)
  const { sessions, partViews, parts, findings, carried } = data
  // The run view's slot says a refusal only (an upload refused while its first import opened it).
  const message = ui.run === null || on.refusals.text !== null ? headerMessage(props) : null
  useEndedLineDrawn(props, message)
  useBenchRingVersion((state) => state.version)
  const open = carried.filter(isOpen).length
  const { devices } = data.realtime
  const { fresh, stale } = benchPartFreshness({
    parts,
    devices,
    open: carried.filter(isOpen),
    views: partViews.views
  })
  const { acting } = on.refusals
  return (
    <BenchHeaderBar
      view={ui.run === null ? { kind: 'live' } : { kind: 'run', runId: ui.run.id }}
      runName={ui.run?.name}
      runFile={runFile}
      runFindings={runFindings}
      overviewOnly={on.recording.overviewOnly}
      onBackToLive={acting(() => ui.setRun(null))}
      routineStop={<RoutineStop projectId={projectId} robotIds={routineRobots(sessions)} />}
      picker={{
        items: bench.model.items,
        views: partViews.views,
        parts,
        sessions: sessions ?? [],
        loaded: partViews.loaded && sessions !== null,
        findingsByPart: findings.byPart,
        stalePartIds: stale,
        onChoose: acting(jump.onChoose),
        onTakeOff: acting(on.takeOff.takeOffItem),
        onTakeOffPart: acting(on.takeOff.takeOffPart),
        onJump: jump.onJump,
        cadNames: data.twin.cadNames,
        onConnect: acting(on.adding.connect)
      }}
      status={{
        parts,
        freshPartIds: fresh,
        stalePartIds: stale,
        openConnections: open,
        endedConnections: carried.length - open
      }}
      findings={{
        projectId,
        findings: findings.findings,
        status: findingsStatus(props),
        openOn: on.handoffs.findingId,
        openSeq: on.handoffs.seq,
        onJump: jump.onJump,
        onChanged: findings.refetch
      }}
      record={{
        startedAt: on.recording.startedAt,
        stalled: on.recording.stalled,
        canRecord: on.recording.canRecord,
        onStart: acting(on.recording.start),
        onStop: acting(on.recording.stop)
      }}
      onAdd={acting(() => ui.setMenuOpen((was) => !was))}
      addRef={ui.addRef}
      addOpen={ui.menuOpen}
      message={message}
    />
  )
}

/** The opened session, its timeline grouped by the part views' sub-assemblies (V9, V4). */
function RunBody({
  projectId,
  run,
  views
}: {
  projectId: string
  run: RunSummary
  views: readonly PartView[]
}): React.JSX.Element {
  const groupOf = useMemo(() => {
    const names = new Map(views.map((view) => [view.entity_id, view.subassembly?.name ?? null]))
    return (partId: string): string | null => names.get(partId) ?? null
  }, [views])
  return <BenchRunView projectId={projectId} run={run} groupOf={groupOf} />
}

/** The grid, or the recorded session that is open in its place. */
function BenchBody(props: BenchProps): React.JSX.Element | null {
  const { projectId, bench, data, ui, on, jump } = props
  const { items } = bench.model
  if (ui.run !== null) {
    return (
      <RunBody key={ui.run.id} projectId={projectId} run={ui.run} views={data.partViews.views} />
    )
  }
  // Parts that were never read are not drawn as an empty bench: the header says what failed.
  if (items.length > 0 && !data.partViews.loaded) return null
  const specs = layoutBenchWindows({
    empty: items.length === 0,
    parts: data.parts,
    twinAt: bench.model.twin_at ?? null,
    derivedAt: bench.model.derived ?? {},
    liveLinks: data.links.length,
    liveSessions: data.carried.filter(isOpen).length,
    rawChannels: items.length === 0 ? 0 : rawChannelRows(data.rawDevices).length,
    view: { kind: 'live' }
  })
  return (
    <BenchWindowGrid
      projectId={projectId}
      specs={specs}
      twin={{ ...data.twin, findings: data.findings.findings }}
      parts={data.parts}
      links={data.links}
      checks={data.checks}
      findingsByPart={data.findings.byPart}
      findingsStatus={findingsStatus(props)}
      rawDevices={data.rawDevices}
      picks={bench.model.picks}
      handlers={{
        onAdd: on.refusals.acting(() => ui.setMenuOpen(true)),
        onPick: (key, signal) => void useBenchLayoutStore.getState().setPick(key, signal),
        onDerivedSeen: noteDerived,
        onJump: jump.onJump,
        actuatorsRef: jump.actuatorsRef
      }}
    />
  )
}

/** The add menu and the two confirms, over the bench column. */
function BenchOverlays({
  bench,
  data,
  ui,
  on,
  onOnboard,
  onNavigate
}: BenchProps): React.JSX.Element {
  const { sources, adding, takeOff } = on
  const close = (): void => ui.setMenuOpen(false)
  return (
    <>
      {ui.menuOpen && ui.run === null && (
        <BenchAddMenu
          views={data.partViews.views}
          viewsRead={data.partViews.loaded && !data.partViews.failed}
          items={bench.model.items}
          runs={sources.runs}
          runsFailed={sources.runsStatus === 'failed'}
          cameraHere={sources.cameraHere}
          openerRef={ui.addRef}
          onAdd={on.add}
          onOpenRun={on.refusals.acting(ui.openRun)}
          onOpenFile={on.refusals.acting(() => ui.fileRef.current?.click())}
          onOpenSimulation={() => onNavigate?.('workspace')}
          onOnboard={() => {
            close()
            onOnboard?.()
          }}
          onClose={close}
        />
      )}
      {adding.restart !== null && (
        <BenchRestartConfirm
          boards={adding.restart}
          headlines={sources.headlines}
          onConfirm={adding.confirmRestart}
          onCancel={adding.cancelRestart}
        />
      )}
      {takeOff.confirm !== null && (
        <BenchTakeOffConfirm
          {...takeOff.confirm}
          onConfirm={takeOff.confirmTakeOff}
          onKeep={takeOff.keep}
        />
      )}
    </>
  )
}

function Bench({
  projectId,
  onOnboard,
  onNavigate
}: Pick<BenchProps, 'projectId' | 'onOnboard' | 'onNavigate'>): React.JSX.Element {
  const bench = useBenchModel(projectId)
  const data = useBenchData(projectId, bench.model.items)
  const ui = useBenchUi()
  const on = useBenchActions(projectId, bench.model.items, data, ui)
  const jump = useBenchJump(data)
  // The shell runs the cameras' captures (decision 32): this screen hands it its camera parts
  // and sessions once its parts are known, so a return whose part read is pending starts nothing.
  useBenchCameraFeed({
    projectId,
    ready: bench !== NO_BENCH && (bench.model.items.length === 0 || data.partViews.loaded),
    parts: data.parts,
    known: data.overlay.known,
    sessions: data.sessions,
    sessionsRead: data.overlay.read,
    benchRecording: on.recording.startedAt !== null
  })
  const props: BenchProps = { projectId, bench, data, ui, on, jump, onOnboard, onNavigate }
  const { column } = jump
  const { fileRef } = ui
  const { chip, pick, cancel, retry } = on.importing
  const onFile = (event: React.ChangeEvent<HTMLInputElement>): void => {
    const file = event.target.files?.[0]
    event.target.value = '' // the same file picked again is a new pick
    if (file) pick(file)
  }
  return (
    <BenchRealtimeContext.Provider value={data.realtime}>
      <div className="bench-screen">
        <div ref={column} className="bench-col">
          <BenchHeader {...props} />
          <div className="bench-col__body">
            <BenchBody {...props} />
          </div>
          {ui.run === null && <RobotLeftovers projectId={projectId} rows={data.links} />}
          <BenchSessionsBar
            projectId={projectId}
            refreshKey={`${on.recording.refreshKey}:${ui.imports}:${on.turns}`}
            onOpenRun={on.refusals.acting(ui.openRun)}
            importForm={<SessionImportForm projectId={projectId} onImported={ui.noteImport} />}
            pendingChip={
              chip && (
                <RecordingUploadChip
                  chip={chip}
                  onCancel={cancel}
                  onRetry={on.refusals.acting(retry)}
                />
              )
            }
          />
          <BenchOverlays {...props} />
        </div>
        {ui.run === null && (
          <input ref={fileRef} type="file" hidden accept={RECORDING_ACCEPT} onChange={onFile} />
        )}
      </div>
    </BenchRealtimeContext.Provider>
  )
}

export function BenchScreen({
  onAddHardware,
  onNavigate
}: BenchScreenProps = {}): React.JSX.Element {
  const project = useWorkspaceStore((state) => state.project)
  if (!project) return NO_PROJECT
  return (
    <Bench
      key={project.id}
      projectId={project.id}
      onOnboard={onAddHardware}
      onNavigate={onNavigate}
    />
  )
}
