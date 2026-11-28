/**
 * "All sessions" (live-bench.md §11): every run of the project, page by page, each a button
 * that opens its run; the session-file import sits under the list (P2-21 passes it in).
 * Escape closes it; the opener takes the focus back.
 */
import { useEffect, useId, useRef, useState } from 'react'
import { BENCH_COPY } from '../benchCopy.constants'
import { listRuns, type RunSummary } from '../runs/runsApi'
import { sessionChipLabel, sessionsCountLabel } from './benchSessionChips'
import './benchSessionsBar.css'

export interface AllSessionsPanelProps {
  projectId: string
  /** Changing it reads the list again from its first page (a recording stopped, an import). */
  refreshKey?: number | string
  onOpenRun: (run: RunSummary) => void
  onClose: () => void
  importForm?: React.ReactNode
}

type PageStatus = 'loading' | 'ready' | 'failed'

interface PageRequest {
  cursor: string | undefined
  attempt: number
}

interface RunPages {
  runs: RunSummary[]
  next: string | null
  status: PageStatus
  loadMore: () => void
  retry: () => void
}

interface PagesState {
  runs: RunSummary[]
  next: string | null
  status: PageStatus
  /** A page past the first has been shown: a read of the first page keeps what it showed. */
  deep: boolean
}

/** The state once a page answered. A later page is appended. The first page replaces the rows,
 * unless later pages are on show: then it is laid over them (its rows first, the others kept by
 * id) and the next page stays that of the deepest page read. Pure. */
function withPage(
  prev: PagesState,
  page: { runs: RunSummary[]; next_cursor: string | null },
  later: boolean
): PagesState {
  if (later)
    return {
      runs: [...prev.runs, ...page.runs],
      next: page.next_cursor,
      status: 'ready',
      deep: true
    }
  if (!prev.deep) return { runs: page.runs, next: page.next_cursor, status: 'ready', deep: false }
  const fresh = new Set(page.runs.map((run) => run.id))
  const kept = prev.runs.filter((run) => !fresh.has(run.id))
  return { runs: [...page.runs, ...kept], next: prev.next, status: 'ready', deep: true }
}

/**
 * The first page on mount; `loadMore` appends the next; `retry` repeats the failed page. A new
 * `refreshKey` reads the first page again, the rows on show staying: the pages `Load more`
 * showed are kept, so a refresh never takes rows away from the person.
 */
function useRunPages(projectId: string, refreshKey: AllSessionsPanelProps['refreshKey']): RunPages {
  const [request, setRequest] = useState<PageRequest>({ cursor: undefined, attempt: 0 })
  const [state, setState] = useState<PagesState>({
    runs: [],
    next: null,
    status: 'loading',
    deep: false
  })
  // A new `refreshKey` asks for the first page again: adjusted while rendering, not in an effect.
  const [readWith, setReadWith] = useState(refreshKey)
  if (readWith !== refreshKey) {
    setReadWith(refreshKey)
    setRequest((prev) => ({ cursor: undefined, attempt: prev.attempt + 1 }))
  }
  useEffect(() => {
    let live = true
    const controller = new AbortController()
    listRuns(projectId, request.cursor, controller.signal).then(
      (page) => {
        if (live) setState((prev) => withPage(prev, page, request.cursor !== undefined))
      },
      () => {
        if (live) setState((prev) => ({ ...prev, status: 'failed' }))
      }
    )
    return () => {
      live = false
      controller.abort()
    }
  }, [projectId, request])
  const again = (cursor: string | undefined): void => {
    setState((prev) => ({ ...prev, status: 'loading' }))
    setRequest((prev) => ({ cursor, attempt: prev.attempt + 1 }))
  }
  return {
    ...state,
    loadMore: () => {
      if (state.next !== null) again(state.next)
    },
    retry: () => again(request.cursor)
  }
}

function PanelFooter({ pages }: { pages: RunPages }): React.JSX.Element | null {
  if (pages.status === 'failed') {
    return (
      <p className="bench-sessions-panel__failed" role="alert">
        {BENCH_COPY.sessions.loadFailed}{' '}
        <button type="button" className="bench-sessions-bar__link" onClick={pages.retry}>
          {BENCH_COPY.header.retry}
        </button>
      </p>
    )
  }
  if (pages.status === 'ready' && pages.runs.length === 0 && pages.next === null) {
    return <p className="bench-sessions-panel__empty">{sessionsCountLabel(0, false)}</p>
  }
  if (pages.status !== 'ready' || pages.next === null) return null
  return (
    <button type="button" className="bench-sessions-bar__link" onClick={pages.loadMore}>
      {BENCH_COPY.sessions.loadMore}
    </button>
  )
}

export function AllSessionsPanel({
  projectId,
  refreshKey,
  onOpenRun,
  onClose,
  importForm
}: AllSessionsPanelProps): React.JSX.Element {
  const pages = useRunPages(projectId, refreshKey)
  const [now] = useState(() => Date.now())
  const panel = useRef<HTMLDivElement>(null)
  const titleId = useId()
  useEffect(() => {
    panel.current?.focus()
  }, [])
  const onKeyDown = (event: React.KeyboardEvent): void => {
    if (event.key !== 'Escape') return
    event.stopPropagation()
    onClose()
  }
  return (
    <div
      ref={panel}
      className="bench-sessions-panel"
      role="dialog"
      aria-labelledby={titleId}
      tabIndex={-1}
      onKeyDown={onKeyDown}
    >
      <h2 id={titleId} className="bench-sessions-panel__title">
        {BENCH_COPY.sessions.all}
      </h2>
      <ul className="bench-sessions-panel__list">
        {pages.runs.map((run) => (
          <li key={run.id}>
            <button
              type="button"
              className="bench-sessions-panel__row"
              onClick={() => onOpenRun(run)}
            >
              {sessionChipLabel(run, now)}
            </button>
          </li>
        ))}
      </ul>
      <PanelFooter pages={pages} />
      {importForm !== undefined && <div className="bench-sessions-panel__import">{importForm}</div>}
    </div>
  )
}
