/**
 * A recording opened from a file (SOLUSDEV-330 P6; live-bench.md §7, §11; spec 1.5, 1.6, 1.19):
 * the upload's progress on the pending chip, the job read each second while it runs, a done job's
 * run handed to the screen. A failed read keeps the chip, marked stale (decision 35); a forgotten
 * job (404) reads `interrupted`. Cancel stops the upload only (6.B9). The `File` stays in memory,
 * for Retry. A workspace move (another account or project) drops everything, asking nothing more.
 */
import {
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
  type Dispatch,
  type SetStateAction
} from 'react'
import { api, type ApiClient } from '../../../lib/api/client'
import { ApiError } from '../../../lib/api/envelope.types'
import {
  useWorkspaceSessionGeneration as useGeneration,
  workspaceSessionGeneration as generationNow
} from '../../graph/workspaceSession'
import type { RefusalSource } from '../actions/useBenchRefusals'
import { BENCH_COPY } from '../benchCopy.constants'
import { decodeRunDetail } from '../runs/runDecoders'
import type { RunSummary } from '../runs/runsApi'
import { SESSION_LIST_STALE_AFTER_MS } from '../useActiveBenchSessions'
import { getImportJob, recordingFileRefusal, uploadRecording } from './recordingApi'
import type { ImportJob, ImportReason, ImportState, RecordingUploadTransport } from './recordingApi'

/** What the pending chip shows. `staleMs`: the age of the last good job read, once stale. */
export type RecordingChip =
  | { phase: 'uploading'; name: string; pct: number }
  | { phase: 'reading' | 'checking'; name: string; staleMs: number | null }
  | { phase: 'failed'; name: string; reason: ImportReason }

export interface RecordingImportOptions {
  projectId: string
  /** The job is done: its run, for the session view. */
  onDone: (run: RunSummary) => void
  /** A recording was filed: the sessions bar is read again. */
  onImported: () => void
  /** The upload's XHR, token and base URL (the hook adds the signal); the reads' client. */
  deps?: { transport?: Omit<RecordingUploadTransport, 'signal'>; client?: ApiClient }
}

/** A refusal (the client's own, or the server's line) goes to the header's slot. */
export interface RecordingImport extends RefusalSource {
  chip: RecordingChip | null
  pick: (file: File) => void
  cancel: () => void
  retry: () => void
}

const JOB_POLL_MS = 1000
const FAILED = BENCH_COPY.recording.failed
/** Upload refusals the chip states by their reason; any other shows the server's line. A drop of
 *  the connection (`network_error`, the client's own code) is an upload that ended early. A 413
 *  (`payload_too_large`) is not here: the desktop refuses an oversized file before sending, so a
 *  413 that arrives is the server's own sentence (a body longer than it said). */
const CHIP_REASON: Partial<Record<string, ImportReason>> = {
  not_a_recording: 'not_a_recording',
  short_body: 'short_body',
  network_error: 'short_body',
  project_cap: 'project_cap'
}

interface Flight {
  readonly file: File
  readonly controller: AbortController
  readonly generation: number
  timer?: ReturnType<typeof setTimeout>
  readAt: number
}

const phaseOf = (state: ImportState): 'reading' | 'checking' =>
  state === 'filing' || state === 'judging' ? 'checking' : 'reading'
const percent = (sent: number, total: number): number =>
  total > 0 ? Math.min(100, Math.max(0, Math.floor((sent * 100) / total))) : 0
/** The client's own code for an answer with no envelope (a proxy's page): no server code. */
const UNCODED = 'unknown_error'
/** A server code of its own: anything else (an answer the strict reader refused, a page with no
 *  envelope) is not the server's refusal (finding 8 of the P6 review, round 2). */
const coded = (cause: unknown): cause is ApiError =>
  cause instanceof ApiError && cause.code !== UNCODED
/** A coded refusal of the server says its own line; anything else says the fixed one, never the
 *  reader's or the client's words. */
const lineOf = (cause: unknown): string =>
  coded(cause) ? cause.message : BENCH_COPY.recording.unreadableAnswer
/** The chip's reason for a refusal; an uncoded 5xx (a proxy's 502 or 504) ended the upload early,
 *  as a dropped connection does, so its file is kept for Retry. */
function reasonOf(cause: unknown): ImportReason | undefined {
  if (!(cause instanceof ApiError)) return undefined
  if (cause.code === UNCODED) return cause.status >= 500 ? 'short_body' : undefined
  return CHIP_REASON[cause.code]
}

async function readRunSummary(
  projectId: string,
  runId: string,
  client: ApiClient
): Promise<RunSummary> {
  const path = `/projects/${encodeURIComponent(projectId)}/bench/runs/${encodeURIComponent(runId)}`
  return decodeRunDetail(await client.request<unknown>(path)).summary
}

/** One import at a time (`active`), and at most one pick sent while it runs (`probe`). */
class RecordingImportFlow {
  private active: Flight | null = null
  private probe: Flight | null = null
  private lastFile: File | null = null
  readonly actions: Omit<RecordingImport, 'chip' | 'error'> = {
    pick: (file) => this.pick(file),
    cancel: () => this.drop(true),
    retry: () => (this.lastFile === null ? undefined : this.pick(this.lastFile)),
    dismissError: () => this.setError(null)
  }

  constructor(
    private options: RecordingImportOptions,
    private readonly setChip: Dispatch<SetStateAction<RecordingChip | null>>,
    private readonly setError: Dispatch<string | null>
  ) {}

  /** The newest render's options: what the next step of a flight reads. */
  use(options: RecordingImportOptions): void {
    this.options = options
  }

  /** Ends every flight; `forget` also clears the chip and the file kept for Retry. */
  drop(forget: boolean): void {
    for (const flight of [this.active, this.probe]) {
      flight?.controller.abort()
      clearTimeout(flight?.timer)
    }
    this.active = null
    this.probe = null
    if (!forget) return
    this.lastFile = null
    this.setChip(null)
  }

  private pick(file: File): void {
    const refusal = recordingFileRefusal(file)
    this.setError(refusal === null ? null : BENCH_COPY.recording.refused[refusal])
    if (refusal === null) this.send(file, this.active === null)
  }

  private live(flight: Flight): boolean {
    const held = this.active === flight || this.probe === flight
    return held && generationNow() === flight.generation
  }

  private send(file: File, shown: boolean): void {
    const controller = new AbortController()
    const flight: Flight = { file, controller, generation: generationNow(), readAt: 0 }
    this.probe?.controller.abort()
    if (shown) this.drop(false)
    if (shown) this.setChip({ phase: 'uploading', name: file.name, pct: 0 })
    if (shown) this.lastFile = file
    this[shown ? 'active' : 'probe'] = flight
    const { projectId, deps } = this.options
    const onProgress = (sent: number, total: number): void => {
      if (this.active !== flight || !this.live(flight)) return
      this.setChip({ phase: 'uploading', name: file.name, pct: percent(sent, total) })
    }
    uploadRecording(projectId, file, onProgress, { ...deps?.transport, signal: controller.signal })
      .then((job) => this.accepted(flight, job))
      .catch((cause: unknown) => this.refused(flight, cause))
  }

  private accepted(flight: Flight, job: ImportJob): void {
    if (!this.live(flight)) return
    if (this.probe === flight) this.drop(false)
    this.active = flight
    this.lastFile = flight.file
    flight.readAt = Date.now()
    void this.follow(flight, job)
  }

  private refused(flight: Flight, cause: unknown): void {
    if (!this.live(flight)) return
    const reason = reasonOf(cause)
    const line = reason !== undefined && coded(cause) ? FAILED[reason] : lineOf(cause)
    if (this.probe === flight) this.probe = null
    else if (reason === undefined) this.drop(true)
    else {
      this.fail(flight, reason)
      // A coded reason says it on the chip alone; an uncoded 5xx also says the fixed line.
      if (coded(cause)) return
    }
    this.setError(line)
  }

  private async follow(flight: Flight, job: ImportJob): Promise<void> {
    if (job.state === 'failed') return this.fail(flight, job.reason ?? 'converter_failed')
    if (job.state !== 'done') {
      this.setChip({ phase: phaseOf(job.state), name: flight.file.name, staleMs: null })
      return this.poll(flight, job.importId)
    }
    if (job.runId === null) return this.fail(flight, 'filing_failed')
    const { projectId, deps, onDone, onImported } = this.options
    const run = await readRunSummary(projectId, job.runId, deps?.client ?? api).catch(() => null)
    if (!this.live(flight)) return
    if (run === null) return this.unread(flight, job.importId)
    this.drop(true)
    onDone(run)
    onImported()
  }

  private poll(flight: Flight, importId: string): void {
    flight.timer = setTimeout(() => void this.read(flight, importId), JOB_POLL_MS)
  }

  private async read(flight: Flight, importId: string): Promise<void> {
    const { projectId, deps } = this.options
    try {
      const job = await getImportJob(projectId, importId, deps?.client ?? api)
      if (!this.live(flight)) return
      flight.readAt = Date.now()
      await this.follow(flight, job)
    } catch (cause) {
      if (!this.live(flight)) return
      if (cause instanceof ApiError && cause.status === 404) return this.fail(flight, 'interrupted')
      this.unread(flight, importId)
    }
  }

  /** A failed read keeps the chip; past the stale time it says how old its words are. */
  private unread(flight: Flight, importId: string): void {
    const age = Date.now() - flight.readAt
    const staleMs = age >= SESSION_LIST_STALE_AFTER_MS ? age : null
    this.setChip((chip) => (chip !== null && 'staleMs' in chip ? { ...chip, staleMs } : chip))
    this.poll(flight, importId)
  }

  private fail(flight: Flight, reason: ImportReason): void {
    this.active = null
    this.setChip({ phase: 'failed', name: flight.file.name, reason })
  }
}

export function useRecordingImport(options: RecordingImportOptions): RecordingImport {
  const generation = useGeneration()
  const [chip, setChip] = useState<RecordingChip | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [flow] = useState(() => new RecordingImportFlow(options, setChip, setError))
  useLayoutEffect(() => {
    flow.use(options)
  })
  // A new workspace session forgets the refusal while rendering, and ends the flights after it.
  const [errorGeneration, setErrorGeneration] = useState(generation)
  if (errorGeneration !== generation) {
    setErrorGeneration(generation)
    setError(null)
  }
  const seen = useRef(generation)
  useEffect(() => {
    if (seen.current === generation) return
    seen.current = generation
    flow.drop(true)
  }, [flow, generation])
  useEffect(() => () => flow.drop(false), [flow])
  return { chip, error, ...flow.actions }
}
