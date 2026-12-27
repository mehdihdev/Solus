// SOLUSDEV-341 (ADR-049): the pop-up `/report` opens. It shows each step while the report is made,
// asks which design when the folder holds several, then becomes the PDF viewer. Closing it while
// the report is being made cancels the work.
import { useCallback, useEffect, useRef, useState } from 'react'
import { ApiError } from '../../lib/api/envelope.types'
import { streamDesignReport, type ReportDesign, type ReportEvent } from './designReport'
import { PdfViewer } from './PdfViewer'
import { addReport, discardReportChat, reportConversation, type ChatArtifact } from './solChatStore'
import { ViewerDialog } from './ViewerDialog'

const FAILED = 'The report could not be made. Please try again.'
const VIEWER = 'You can view this project but not make reports in it. Ask a team admin for access.'

function failure(error: unknown): string {
  if (!(error instanceof ApiError)) return FAILED
  return error.status === 403 ? VIEWER : error.message
}

/** Runs one report at a time and keeps the newest event; leaving the pop-up aborts it. */
function useReport(projectId: string): {
  event: ReportEvent | null
  start: (projectPath?: string) => void
} {
  const [event, setEvent] = useState<ReportEvent | null>(null)
  const running = useRef<AbortController | null>(null)
  /** The chat opened for this report, until the report is in it. */
  const unused = useRef<string | null>(null)
  const start = useCallback(
    (projectPath?: string) => {
      running.current?.abort()
      const controller = new AbortController()
      running.current = controller
      const { signal } = controller
      setEvent(null)
      const run = async (): Promise<void> => {
        const { id: conversationId, isNew } = await reportConversation(projectId)
        let last: ReportEvent | null = null
        if (signal.aborted) return isNew ? discardReportChat(projectId, conversationId) : undefined
        if (isNew) unused.current = conversationId
        await streamDesignReport({
          projectId,
          conversationId,
          projectPath,
          signal,
          onEvent: (next) => {
            if (signal.aborted) return
            last = next
            setEvent(next)
            if (next.type !== 'report') return
            unused.current = null
            addReport(projectId, conversationId, next.artifact)
          }
        })
        if ((last as ReportEvent | null)?.type === 'progress' || last === null) {
          throw new Error('the stream ended early')
        }
      }
      run().catch((error: unknown) => {
        if (signal.aborted) return
        setEvent({ type: 'error', message: failure(error) })
      })
    },
    [projectId]
  )
  useEffect(() => {
    // Deferred, so React's development double mount does not start two.
    const timer = setTimeout(start, 0)
    return () => {
      clearTimeout(timer)
      running.current?.abort()
      if (unused.current) discardReportChat(projectId, unused.current)
      unused.current = null
    }
  }, [start, projectId])
  return { event, start }
}

function DesignList({
  designs,
  onPick
}: {
  designs: readonly ReportDesign[]
  onPick: (path: string) => void
}): React.JSX.Element {
  return (
    <div className="sol-report-body">
      <p>Which design should the report be about?</p>
      <ul className="sol-report-designs" aria-label="Designs">
        {designs.map((design) => (
          <li key={design.path}>
            <button type="button" className="sol-file-item" onClick={() => onPick(design.path)}>
              <span className="sol-file-name">{design.name}</span>
              <span className="sol-file-hint">
                {design.path}
                {design.openInKicad && ' · open in KiCad'}
              </span>
            </button>
          </li>
        ))}
      </ul>
    </div>
  )
}

function Making({ event }: { event: ReportEvent | null }): React.JSX.Element {
  const { step, steps, label } =
    event?.type === 'progress' ? event : { step: 0, steps: 8, label: 'Finding the design' }
  return (
    <div className="sol-report-body">
      <p role="status">{label}…</p>
      <progress aria-label="Report progress" max={steps} value={step} />
      <p className="sol-report-note">
        Made from the files as last saved. Closing this window cancels it.
      </p>
    </div>
  )
}

export function ReportDialog({
  projectId,
  onClose
}: {
  projectId: string
  onClose: () => void
}): React.JSX.Element {
  const { event, start } = useReport(projectId)
  if (event?.type === 'report') {
    const artifact: ChatArtifact = { ...event.artifact, filedTo: null }
    return <PdfViewer projectId={projectId} artifact={artifact} onClose={onClose} />
  }
  return (
    <ViewerDialog title="Design report" hint="" onClose={onClose}>
      {event?.type === 'designs' ? (
        <DesignList designs={event.designs} onPick={start} />
      ) : event?.type === 'error' ? (
        <div className="sol-report-body" role="alert">
          <p>{event.message}</p>
          <button type="button" className="sol-region-ask" onClick={() => start()}>
            Try again
          </button>
        </div>
      ) : (
        <Making event={event} />
      )}
    </ViewerDialog>
  )
}
