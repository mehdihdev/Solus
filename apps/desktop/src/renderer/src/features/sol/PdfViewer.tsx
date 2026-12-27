// SOLUSDEV-341 (ADR-049): a stored PDF, opened: thumbnails, zoom, Save and Print. Save and Print
// are main's (the system's own dialogs); outside the desktop app they are not offered.
import { useEffect, useState } from 'react'
import { ApiError } from '../../lib/api/envelope.types'
import { PdfPages } from './PdfPages'
import { openPdf, type PdfDocument } from './pdfDocument'
import { fetchArtifactBlob } from './solApi'
import { ViewerDialog } from './ViewerDialog'
import type { ChatArtifact } from './solChatStore'

const MAX_PDF_BYTES = 8 * 1024 * 1024
const ZOOMS = [0.5, 0.75, 1, 1.5, 2, 3] as const
const FIT = ZOOMS.indexOf(1)

type State =
  | { kind: 'loading' }
  | { kind: 'ready'; pdf: PdfDocument; bytes: Uint8Array }
  | { kind: 'error'; note: string }

/** The store keeps an unfiled report for 60 days; after that it answers 404. */
function failure(error: unknown): string {
  return error instanceof ApiError && error.status === 404
    ? 'This report is no longer stored. Run /report to make it again, and save or file the ones to keep.'
    : 'This PDF could not be opened.'
}

function usePdf(projectId: string, artifactId: string): State {
  const [state, setState] = useState<State>({ kind: 'loading' })
  useEffect(() => {
    let live = true
    let opened: PdfDocument | null = null
    const load = async (): Promise<void> => {
      const blob = await fetchArtifactBlob(projectId, artifactId, { maxBytes: MAX_PDF_BYTES })
      const bytes = new Uint8Array(await blob.arrayBuffer())
      const pdf = await openPdf(bytes)
      if (!live) return pdf.close()
      opened = pdf
      setState({ kind: 'ready', pdf, bytes })
    }
    load().catch((error: unknown) => live && setState({ kind: 'error', note: failure(error) }))
    return () => {
      live = false
      opened?.close()
    }
  }, [projectId, artifactId])
  return state
}

const FAILED = { save: 'It could not be saved.', print: 'It could not be printed.' } as const

function FileButtons({
  title,
  bytes,
  onNote
}: {
  title: string
  bytes: Uint8Array
  onNote: (note: string | null) => void
}): React.JSX.Element | null {
  const [busy, setBusy] = useState(false)
  const documents = window.solus?.documents
  if (!documents) return null
  const run = async (what: 'save' | 'print'): Promise<void> => {
    setBusy(true)
    onNote(null)
    const answer = await (what === 'save' ? documents.save(title, bytes) : documents.print(bytes))
    setBusy(false)
    if (answer.ok) onNote(what === 'save' ? 'Saved.' : 'Sent to the printer.')
    else if (answer.reason !== 'cancelled') onNote(FAILED[what])
  }
  return (
    <>
      {(['save', 'print'] as const).map((what) => (
        <button
          key={what}
          type="button"
          className="sol-region-ask"
          disabled={busy}
          onClick={() => void run(what)}
        >
          {what === 'save' ? 'Save' : 'Print'}
        </button>
      ))}
    </>
  )
}

export function PdfViewer({
  projectId,
  artifact,
  onClose
}: {
  projectId: string
  artifact: ChatArtifact
  onClose: () => void
}): React.JSX.Element {
  const state = usePdf(projectId, artifact.artifactId)
  const [step, setStep] = useState(FIT)
  const [note, setNote] = useState<string | null>(null)
  const ready = state.kind === 'ready'
  const pages = ready ? state.pdf.pages.length : 0
  return (
    <ViewerDialog
      title={artifact.title}
      hint={
        <span role="status">{note ?? (ready ? `${pages} page${pages === 1 ? '' : 's'}` : '')}</span>
      }
      onClose={onClose}
      actions={
        ready && (
          <>
            <span className="sol-pdf-zoom">
              <button
                type="button"
                className="sol-region-ask"
                aria-label="Zoom out"
                disabled={step === 0}
                onClick={() => setStep(step - 1)}
              >
                −
              </button>
              <span>{Math.round(ZOOMS[step] * 100)}%</span>
              <button
                type="button"
                className="sol-region-ask"
                aria-label="Zoom in"
                disabled={step === ZOOMS.length - 1}
                onClick={() => setStep(step + 1)}
              >
                +
              </button>
            </span>
            <FileButtons title={artifact.title} bytes={state.bytes} onNote={setNote} />
          </>
        )
      }
    >
      {ready ? (
        <PdfPages pdf={state.pdf} zoom={ZOOMS[step]} />
      ) : (
        <p className="sol-viewer-note">
          {state.kind === 'loading' ? 'Opening the PDF…' : state.note}
        </p>
      )}
    </ViewerDialog>
  )
}
