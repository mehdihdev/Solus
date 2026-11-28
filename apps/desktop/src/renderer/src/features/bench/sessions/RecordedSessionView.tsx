/**
 * The view of one recorded session (spec 1.15; live-bench.md §11a), in the grid's place while a
 * session is open. A grid of 6 tracks: the session line and its recording lines (V6), a left
 * column (What happened, Findings, the comparison, What changed, What to try next, the downloads)
 * and the timeline. Every time counts from `summary.started_at` (V1). Its findings are tagged in a
 * focus store of its own (V2), so nothing here renumbers the live bench's tags; a finding click
 * moves the playhead to its first occurrence and opens its first subject's row (V3). A converted
 * recording (P6, V14) shows its part windows on open, before Replay, with the scrubber under them;
 * the scrubber, the finding tags and the clock move the one playhead.
 */
import {
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type JSX,
  type RefObject
} from 'react'
import { useStore } from 'zustand'
import { workspaceSessionGeneration } from '../../graph/workspaceSession'
import { BENCH_COPY } from '../benchCopy.constants'
import type { TaggedFinding } from '../benchScreen.types'
import { createFindingFocusStore, FindingFocusContext } from '../findings/benchFindingFocusStore'
import type { RecordingTopics } from '../recordings/recordingApi'
import { RecordingRawChannels } from '../recordings/RecordingRawChannels'
import { ThisRecordingWindow } from '../recordings/ThisRecordingWindow'
import { RobotPullLine } from '../robotlink/RobotPullLine'
import {
  isConvertedRun,
  useRecordingTopics,
  type RecordingTopicsRead
} from '../recordings/useRecordingTopics'
import type { RunDetail, RunSummary } from '../runs/runsApi'
import { LookCountLine } from './LookCountLine'
import { orderedFindings, recordedFindingTimes } from './recordedFindingOrder'
import { RecordedFindings } from './RecordedFindings'
import {
  RecordedTimeline,
  type RecordedTimelineGap,
  type RecordedTimelineTag,
  type RecordedTimelineVideo
} from './RecordedTimeline'
import { RecordedWriteUp, RecordedWriteUpBlocks } from './RecordedWriteUp'
import {
  buildRecordedRows,
  formatSessionClock,
  recordedBucketMs,
  sessionLine,
  type RecordedGroup,
  type RecordedRow
} from './recordedSessionModel'
import { useOpenedSessionFindings } from './openedSessionFindings'
import { RecordedReplayWindows } from './RecordedReplayWindows'
import { fetchRunFile, runFileName, saveRunFile, type RunFileKind } from './runFiles'
import { recordedSpanMs, useRecordedSession, type RecordedSessionState } from './useRecordedSession'
import { RunScrubber } from './RunScrubber'
import { useRunReplay, type RunReplay } from './useRunReplay'
import '../panels/benchPanels.css'
import './recordedSession.css'

export interface RecordedSessionViewProps {
  projectId: string
  run: RunSummary
  /** A part's group in the timeline (the part view's sub-assembly); absent: one group. */
  groupOf?: (partId: string) => string | null
}

const ONE_GROUP = (): string | null => null
/** The timeline's label column and its padding, which a window read's points leave out. */
const TIMELINE_CHROME_PX = 150 + 24
const DEFAULT_POINTS = 600

const msFrom = (origin: string, at: string): number => Date.parse(at) - Date.parse(origin)

function timelineTags(detail: RunDetail): RecordedTimelineTag[] {
  const { started_at } = detail.summary
  return orderedFindings(detail.manifest.findings ?? [], started_at).flatMap((f) => {
    const times = recordedFindingTimes(f, started_at)
    return times ? [{ findingId: f.finding_id, ...times }] : []
  })
}

function timelineGaps(detail: RunDetail): RecordedTimelineGap[] {
  const { started_at } = detail.summary
  return (detail.recording?.gaps ?? []).map((g) => ({
    fromMs: msFrom(started_at, g.from_at),
    toMs: msFrom(started_at, g.to_at),
    count: g.count
  }))
}

/** The points a window read asks for a row opened from outside the timeline. */
function pointsOf(timeline: HTMLElement | null): number {
  const width = (timeline?.getBoundingClientRect().width ?? 0) - TIMELINE_CHROME_PX
  return width > 0 ? Math.round(width) : DEFAULT_POINTS
}

/** The first of a finding's subjects that has a row. */
function rowOf(groups: readonly RecordedGroup[], subjects: readonly string[]): RecordedRow | null {
  const rows = groups.flatMap((g) => g.rows)
  for (const id of subjects) {
    const row = rows.find((r) => r.partId === id || (r.partId === null && r.deviceId === id))
    if (row) return row
  }
  return null
}

interface JumpArgs {
  detail: RunDetail | null
  groups: readonly RecordedGroup[]
  session: RecordedSessionState
  timeline: RefObject<HTMLDivElement | null>
  setPlayhead: (ms: number) => void
}

/** V3: the playhead to the finding's first occurrence, its row opened and scrolled into view. */
function useFindingJump({ detail, groups, session, timeline, setPlayhead }: JumpArgs) {
  const [scrollTo, setScrollTo] = useState<{ key: string; seq: number } | null>(null)
  useEffect(() => {
    if (!scrollTo) return
    const rows = timeline.current?.querySelectorAll<HTMLElement>('[data-row]') ?? []
    const row = [...rows].find((el) => el.getAttribute('data-row') === scrollTo.key)
    row?.scrollIntoView?.({ block: 'nearest' })
  }, [scrollTo, timeline])
  return (findingId: string): void => {
    const finding = detail?.manifest.findings?.find((f) => f.finding_id === findingId)
    if (!detail || !finding) return
    const times = recordedFindingTimes(finding, detail.summary.started_at)
    if (times) setPlayhead(Math.max(0, times.fromMs))
    const row = rowOf(groups, finding.subjects)
    if (!row) return
    if (row.partId !== null) session.openRow(row.partId, pointsOf(timeline.current))
    setScrollTo((prev) => ({ key: row.key, seq: (prev?.seq ?? 0) + 1 }))
  }
}

/** V6: the line of a stop that ends the full rate before the run (the session cap, a lost run). */
const STOP_NOTES: Partial<Record<string, (t: string) => string>> = {
  session_cap: BENCH_COPY.session.capStopped,
  interrupted: BENCH_COPY.session.interruptedStopped
}

/** RV4: a video stop by its writer reads its own line; P4's stops read P4's. */
const VIDEO_STOPS: ReadonlySet<string> = new Set(['segment_limit', 'writer_failed'])

/** RV4's guard: the video's fields are read only when the visible manifest lists a camera row. */
const seesVideo = (detail: RunDetail): boolean =>
  detail.manifest.sensors.some((s) => s.kind === 'camera')

/** The video's line: its own for a writer's stop, else P4's when `stop_reason` does not say it. */
function videoStopLine(detail: RunDetail, clock: (at: string) => string): string | null {
  const recording = detail.recording
  const reason = recording?.sensor_stop_reason
  const at = recording?.sensor_stopped_at
  if (!recording || !reason || !at || !seesVideo(detail)) return null
  if (VIDEO_STOPS.has(reason)) return BENCH_COPY.session.videoStopped(clock(at))
  const line = reason === recording.stop_reason ? undefined : STOP_NOTES[reason]
  return line ? line(clock(at)) : null
}

function stopLines(detail: RunDetail): string[] {
  const { recording } = detail
  const clock = (at: string): string => formatSessionClock(msFrom(detail.summary.started_at, at))
  const line = STOP_NOTES[recording?.stop_reason ?? '']
  const p4 = line && recording?.stopped_at ? [line(clock(recording.stopped_at))] : []
  const video = videoStopLine(detail, clock)
  return video === null ? p4 : [...p4, video]
}

/** RV2, RV4: what the camera rows draw; no video gap unless a camera row is visible. */
function timelineVideo(projectId: string, detail: RunDetail): RecordedTimelineVideo {
  const { started_at } = detail.summary
  const gaps = seesVideo(detail) ? (detail.recording?.sensor_gaps ?? []) : []
  return {
    projectId,
    runId: detail.summary.id,
    sensors: detail.manifest.sensors,
    gaps: gaps.map((g) => ({
      fromMs: msFrom(started_at, g.from_at),
      toMs: msFrom(started_at, g.to_at),
      count: g.count
    }))
  }
}

function SessionNotes({ detail }: { detail: RunDetail }): JSX.Element | null {
  const recording = detail.recording
  const notes = stopLines(detail)
  // Widened: the server's reasons, whatever the mirror type names (bench-runs.md).
  const reason: string | null = recording?.overview_only_reason ?? null
  if (reason === 'project_cap') notes.push(BENCH_COPY.session.overviewOnly)
  if (reason === 'spool_unavailable') notes.push(BENCH_COPY.session.spoolUnavailable)
  if (notes.length === 0) return null
  return (
    <>
      {notes.map((note) => (
        <p key={note} className="recorded-session__notes">
          {note}
        </p>
      ))}
    </>
  )
}

interface DownloadsProps {
  projectId: string
  detail: RunDetail
}

/** V8: the full-rate recording when there is one, and the session file. */
function SessionDownloads({ projectId, detail }: DownloadsProps): JSX.Element {
  const [failed, setFailed] = useState(false)
  const { id, name } = detail.summary
  const download = async (file: RunFileKind): Promise<void> => {
    const generation = workspaceSessionGeneration()
    setFailed(false)
    try {
      const blob = await fetchRunFile(projectId, id, file)
      if (generation === workspaceSessionGeneration()) saveRunFile(blob, runFileName(name, file))
    } catch {
      if (generation === workspaceSessionGeneration()) setFailed(true)
    }
  }
  const recorded = (detail.manifest.segments ?? []).length > 0
  return (
    <div className="recorded-session__downloads">
      {recorded && (
        <button type="button" onClick={() => void download('recording')}>
          {BENCH_COPY.session.downloadRecording}
        </button>
      )}
      <button type="button" onClick={() => void download('manifest')}>
        {BENCH_COPY.session.downloadManifest}
      </button>
      {failed && <p role="alert">{BENCH_COPY.session.downloadFailed}</p>}
    </div>
  )
}

interface BodyProps {
  projectId: string
  detail: RunDetail
  session: RecordedSessionState
  groupOf: (partId: string) => string | null
  /** A converted recording's topics read, once it answered (P6); null for any other run. */
  recording: RecordingTopicsRead | null
}

interface RecordingRowProps {
  projectId: string
  recording: RecordingTopicsRead & { topics: RecordingTopics }
  groups: readonly RecordedGroup[]
  timeline: RefObject<HTMLDivElement | null>
}

/** P6: a converted recording's two windows, a bench-grid row above the session line. */
function RecordingRow({ projectId, recording, groups, timeline }: RecordingRowProps): JSX.Element {
  const { topics, stale } = recording
  return (
    <div className="bench-grid recorded-session__recording">
      <ThisRecordingWindow topics={topics} stale={stale} />
      <RecordingRawChannels
        projectId={projectId}
        topics={topics}
        groups={groups}
        timeline={timeline}
        stale={stale}
      />
    </div>
  )
}

const answered = (
  read: RecordingTopicsRead | null
): read is RecordingTopicsRead & { topics: RecordingTopics } => read?.topics != null

interface PlaybackProps {
  projectId: string
  detail: RunDetail
  replay: RunReplay
  playheadMs: number
  spanMs: number
  /** A converted recording's topics, once they answered; null for any other run. */
  topics: RecordingTopics | null
  tags: readonly RecordedTimelineTag[]
  onSeek: (ms: number) => void
  onJump: (findingId: string) => void
}

/** The part windows (after Replay; on open for a converted recording, Q14(a)) and, for a converted
 *  recording, the scrubber under them (V14). */
function SessionPlayback(props: PlaybackProps): JSX.Element {
  const { replay, topics } = props
  return (
    <>
      {(replay.started || topics !== null) && (
        <RecordedReplayWindows
          projectId={props.projectId}
          detail={props.detail}
          ring={replay.ring}
          playheadMs={props.playheadMs}
          recording={topics}
        />
      )}
      {topics !== null && (
        <RunScrubber
          spanMs={props.spanMs}
          playheadMs={props.playheadMs}
          playing={replay.playing}
          marks={props.tags}
          onPlay={replay.play}
          onPause={replay.pause}
          onSeek={props.onSeek}
          onJump={props.onJump}
        />
      )}
    </>
  )
}

/** V6, V7: the session line and its Replay / Pause button. */
function SessionLine({ detail, replay }: { detail: RunDetail; replay: RunReplay }): JSX.Element {
  return (
    <div className="recorded-session__line">
      <span>{sessionLine(detail, new Date())}</span>
      <button
        type="button"
        aria-pressed={replay.playing}
        onClick={replay.playing ? replay.pause : replay.play}
      >
        {replay.playing ? BENCH_COPY.session.pause : BENCH_COPY.session.replay}
      </button>
    </div>
  )
}

function SessionBody(props: BodyProps): JSX.Element {
  const { projectId, detail, session, groupOf, recording } = props
  const [playheadMs, setPlayhead] = useState(0)
  const timeline = useRef<HTMLDivElement | null>(null)
  const groups = useMemo(() => buildRecordedRows(detail, groupOf), [detail, groupOf])
  const bucketMs = useMemo(() => recordedBucketMs(detail), [detail])
  const jump = useFindingJump({ detail, groups, session, timeline, setPlayhead })
  const spanMs = recordedSpanMs(detail, new Date())
  const topics = answered(recording) ? recording.topics : null
  const windowsOnOpen = topics !== null
  const replay = useRunReplay({ projectId, detail, spanMs, playheadMs, setPlayhead, windowsOnOpen })
  const tags = timelineTags(detail)
  const { write_up: writeUp } = detail
  const { origin, status } = detail.summary
  return (
    <>
      {answered(recording) && (
        <RecordingRow
          projectId={projectId}
          recording={recording}
          groups={groups}
          timeline={timeline}
        />
      )}
      <SessionPlayback
        projectId={projectId}
        detail={detail}
        replay={replay}
        playheadMs={playheadMs}
        spanMs={spanMs}
        topics={topics}
        tags={tags}
        onSeek={setPlayhead}
        onJump={jump}
      />
      <SessionLine detail={detail} replay={replay} />
      <RobotPullLine projectId={projectId} detail={detail} onChanged={session.reread} />
      <LookCountLine modelCalls={detail.modelCalls} />
      <SessionNotes detail={detail} />
      <div className="recorded-session__left">
        <RecordedWriteUp
          writeUp={writeUp}
          phase={session.phase}
          regenerating={session.regenerating}
          regenerateFailed={session.regenerateFailed}
          canWrite={origin === 'live' && status !== 'running'}
          spanMs={spanMs}
          onWriteAgain={() => void session.regenerate()}
        />
        <RecordedFindings
          findings={detail.manifest.findings ?? []}
          startedAt={detail.summary.started_at}
          spanMs={spanMs}
          lines={session.phase === 'written' ? (writeUp?.blocks.findings ?? []) : []}
          onJump={jump}
        />
        <RecordedWriteUpBlocks writeUp={writeUp} phase={session.phase} spanMs={spanMs} />
        <SessionDownloads projectId={projectId} detail={detail} />
      </div>
      <div className="recorded-session__timeline" ref={timeline}>
        <RecordedTimeline
          rows={groups}
          startedAt={detail.summary.started_at}
          spanMs={spanMs}
          bucketMs={bucketMs}
          playheadMs={playheadMs}
          tags={tags}
          gaps={timelineGaps(detail)}
          openRows={session.openRows}
          windows={session.windows}
          onJump={jump}
          onOpenRow={session.openRow}
          onCloseRow={session.closeRow}
          video={timelineVideo(projectId, detail)}
        />
      </div>
    </>
  )
}

/** V9: the header's findings chip counts this view's own read; forgotten when the view goes. */
function useHeaderFindingCount(runId: string, detail: RunDetail | null): void {
  const count = detail === null ? null : (detail.manifest.findings ?? []).length
  useEffect(() => {
    if (count === null) return
    const { say, forget } = useOpenedSessionFindings.getState()
    say(runId, count)
    return () => forget(runId)
  }, [runId, count])
}

/** A converted recording's topics read again showing MORE channels mapped to parts (an approved
 *  `[Map]` card re-filed, P6 review finding 9): the run detail is read again, once per rise, so
 *  the newly mapped part's window appears. Never on the first count of a run, an equal or a
 *  falling one. */
function useDetailOnMappedRise(
  runId: string,
  topics: RecordingTopics | null,
  reread: () => void
): void {
  const mapped = topics === null ? null : topics.channels.filter((c) => c.partId !== null).length
  const seen = useRef<{ runId: string; mapped: number } | null>(null)
  useEffect(() => {
    if (mapped === null) return
    const before = seen.current?.runId === runId ? seen.current.mapped : null
    seen.current = { runId, mapped }
    if (before !== null && mapped > before) reread()
  }, [runId, mapped, reread])
}

const NO_TAGGED: readonly TaggedFinding[] = []

/** The view's own findings in tag order: each with the time its first occurrence starts. */
function taggedFindings(detail: RunDetail): TaggedFinding[] {
  const { started_at } = detail.summary
  return orderedFindings(detail.manifest.findings ?? [], started_at).map((f) => ({
    id: f.finding_id,
    at: recordedFindingTimes(f, started_at)?.fromMs ?? Number.POSITIVE_INFINITY
  }))
}

export function RecordedSessionView(props: RecordedSessionViewProps): JSX.Element {
  const { projectId, run, groupOf = ONE_GROUP } = props
  const session = useRecordedSession(projectId, run.id)
  const [focus] = useState(createFindingFocusStore)
  const { detail } = session
  const tagged = useMemo(() => (detail ? taggedFindings(detail) : NO_TAGGED), [detail])
  // The tags are numbered in a layout effect, and the body waits for them: the findings never
  // show untagged (a passive effect numbered them one render after they first showed).
  useLayoutEffect(() => focus.getState().setFindings(tagged), [tagged, focus])
  const tagsReady = useStore(focus, (state) => tagged.every((f) => state.tags.has(f.id)))
  useHeaderFindingCount(run.id, detail)
  const recording = useRecordingTopics(projectId, isConvertedRun(run) ? run.id : null)
  useDetailOnMappedRise(run.id, recording.topics, session.reread)
  return (
    <FindingFocusContext.Provider value={focus}>
      <section className="recorded-session" aria-label={run.name}>
        {session.loadFailed && <p role="alert">{BENCH_COPY.sessions.loadFailed}</p>}
        {detail && tagsReady && (
          <SessionBody
            projectId={projectId}
            detail={detail}
            session={session}
            groupOf={groupOf}
            recording={recording.topics === null ? null : recording}
          />
        )}
      </section>
    </FindingFocusContext.Provider>
  )
}
