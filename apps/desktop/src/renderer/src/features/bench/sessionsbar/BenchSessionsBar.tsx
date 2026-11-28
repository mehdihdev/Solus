/**
 * The sessions bar at the foot of the bench (live-bench.md §11): the count, the four newest
 * runs as chips, and "All sessions". It reads the first page of runs on mount and whenever
 * `refreshKey` changes, and so does the open "All sessions" list; a chip opens its run through
 * `onOpenRun` (the screen shows it).
 */
import { useCallback, useEffect, useRef, useState } from 'react'
import { useWorkspaceSessionGeneration } from '../../graph/workspaceSession'
import { BENCH_COPY } from '../benchCopy.constants'
import { listRuns, type RunSummary } from '../runs/runsApi'
import { AllSessionsPanel } from './AllSessionsPanel'
import { sessionChips, sessionsCountLabel } from './benchSessionChips'
import './benchSessionsBar.css'

export interface BenchSessionsBarProps {
  projectId: string
  /** Changing it reads the first page again (a recording started or stopped, whoever did it; an
   *  import; a take-off; the end of a SOL turn on the bench). */
  refreshKey?: number | string
  onOpenRun: (run: RunSummary) => void
  /** The session-file import, rendered under the "All sessions" list (P2-21). */
  importForm?: React.ReactNode
  /** A recording file being opened (P6): its pending chip, before the run chips. */
  pendingChip?: React.ReactNode
}

const TICK_MS = 1000
/** The bar's accessible name. `BENCH_COPY.sessions` holds only the count formatter. */
const NAV_NAME = 'Sessions'

interface FirstPage {
  runs: RunSummary[]
  more: boolean
  status: 'loading' | 'ready' | 'failed'
  /** When the last read answered: the clock the chips are worded against until the next tick. */
  at: number
}

function useFirstRunsPage(
  projectId: string,
  refreshKey: BenchSessionsBarProps['refreshKey']
): FirstPage & { retry: () => void } {
  const [attempt, setAttempt] = useState(0)
  const [page, setPage] = useState<FirstPage>({ runs: [], more: false, status: 'loading', at: 0 })
  useEffect(() => {
    let live = true
    const controller = new AbortController()
    listRuns(projectId, undefined, controller.signal).then(
      (result) => {
        if (!live) return
        const more = result.next_cursor !== null
        setPage({ runs: result.runs, more, status: 'ready', at: Date.now() })
      },
      () => {
        if (live) setPage((prev) => ({ ...prev, status: 'failed' }))
      }
    )
    return () => {
      live = false
      controller.abort()
    }
  }, [projectId, refreshKey, attempt])
  const retry = useCallback(() => setAttempt((n) => n + 1), [])
  return { ...page, retry }
}

/** A clock that ticks once a second only while some run is recording. */
function useTick(active: boolean): number {
  const [tick, setTick] = useState(0)
  useEffect(() => {
    if (!active) return
    const timer = window.setInterval(() => setTick(Date.now()), TICK_MS)
    return () => window.clearInterval(timer)
  }, [active])
  return tick
}

function CountOrFailure({ page }: { page: FirstPage & { retry: () => void } }): React.JSX.Element {
  if (page.status === 'failed') {
    return (
      <span className="bench-sessions-bar__failed" role="alert">
        {BENCH_COPY.sessions.loadFailed}{' '}
        <button type="button" className="bench-sessions-bar__link" onClick={page.retry}>
          {BENCH_COPY.header.retry}
        </button>
      </span>
    )
  }
  return (
    <span className="bench-sessions-bar__count">
      {page.status === 'ready' ? sessionsCountLabel(page.runs.length, page.more) : null}
    </span>
  )
}

function SessionsBarBody({
  projectId,
  refreshKey,
  onOpenRun,
  importForm,
  pendingChip
}: BenchSessionsBarProps): React.JSX.Element {
  const page = useFirstRunsPage(projectId, refreshKey)
  const tick = useTick(page.runs.some((run) => run.status === 'running'))
  const chips = sessionChips(page.runs, Math.max(tick, page.at))
  const [open, setOpen] = useState(false)
  const opener = useRef<HTMLButtonElement>(null)
  const close = (): void => {
    setOpen(false)
    opener.current?.focus()
  }
  const openRun = (run: RunSummary): void => {
    setOpen(false)
    onOpenRun(run)
  }
  return (
    <nav className="bench-sessions-bar" aria-label={NAV_NAME}>
      <CountOrFailure page={page} />
      <div className="bench-sessions-bar__chips">
        {pendingChip}
        {chips.map((chip) => (
          <button
            key={chip.run.id}
            type="button"
            className="bench-sessions-bar__chip"
            data-tone={chip.tone}
            title={chip.label}
            onClick={() => onOpenRun(chip.run)}
          >
            {chip.label}
          </button>
        ))}
      </div>
      <button
        ref={opener}
        type="button"
        className="bench-sessions-bar__link bench-sessions-bar__all"
        aria-haspopup="dialog"
        aria-expanded={open}
        onClick={() => setOpen((was) => !was)}
      >
        {BENCH_COPY.sessions.all}
      </button>
      {open && (
        <AllSessionsPanel
          projectId={projectId}
          refreshKey={refreshKey}
          onOpenRun={openRun}
          onClose={close}
          importForm={importForm}
        />
      )}
    </nav>
  )
}

/** Keyed by project and workspace generation, so nothing of another project or account stays. */
export function BenchSessionsBar(props: BenchSessionsBarProps): React.JSX.Element {
  const generation = useWorkspaceSessionGeneration()
  return <SessionsBarBody key={`${props.projectId}:${generation}`} {...props} />
}
