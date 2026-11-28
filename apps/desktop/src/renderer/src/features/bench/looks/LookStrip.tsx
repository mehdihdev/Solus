/**
 * A look finding's strip (SOLUSDEV-330 P7, spec 1.17; live-bench.md §10 "A look's finding"), in
 * `FindingCard` for a `sol_look` finding: the label, the look's note read once, its stills (at most
 * 3) each drawn on a canvas through an injected `createImageBitmap(new Blob([bytes]))` (never an
 * object URL: the CSP's `img-src` allows none), and `What SOL saw` / `What to check` with the model's
 * words as React text only. A `404` (the camera is hidden from this person) shows the hidden line
 * and no strip; any other failure shows nothing. A still is fetched only from the note's own list.
 */
import { useEffect, useRef, useState, type JSX } from 'react'
import { BENCH_COPY } from '../benchCopy.constants'
import type { ImageBitmapLike } from '../media/cameraSource'
import { fetchLookStill, getLookNote, type LookNoteView, type LookStillView } from './lookApi'
import './looks.css'

/** The strip's browser half, injected so vitest runs without `createImageBitmap` or a canvas. */
export interface LookDrawDeps {
  createImageBitmap: (jpeg: Blob) => Promise<ImageBitmapLike>
  context: (canvas: HTMLCanvasElement) => {
    drawImage(image: ImageBitmapLike, x: number, y: number, width: number, height: number): void
  } | null
}

function browserLookDrawDeps(): LookDrawDeps {
  return {
    createImageBitmap: (jpeg) => createImageBitmap(jpeg),
    context: (canvas) => canvas.getContext('2d') as unknown as ReturnType<LookDrawDeps['context']>
  }
}

const BROWSER_DRAW = browserLookDrawDeps()
const STILLS_SHOWN = 3

type NoteState =
  | { kind: 'loading' }
  | { kind: 'ready'; note: LookNoteView }
  | { kind: 'hidden' }
  | { kind: 'failed' }

/** The note, read once for this finding; null from the route is the hidden camera's `404`. */
function useLookNote(projectId: string, findingId: string): NoteState {
  const [state, setState] = useState<NoteState>({ kind: 'loading' })
  useEffect(() => {
    let live = true
    getLookNote(projectId, findingId).then(
      (note) => live && setState(note === null ? { kind: 'hidden' } : { kind: 'ready', note }),
      () => live && setState({ kind: 'failed' })
    )
    return () => {
      live = false
    }
  }, [projectId, findingId])
  return state
}

/** The still's bytes drawn on the canvas; the bitmap is closed whatever happens. */
async function drawLookStill(
  canvas: HTMLCanvasElement,
  bytes: ArrayBuffer,
  still: LookStillView,
  deps: LookDrawDeps
): Promise<void> {
  const bitmap = await deps.createImageBitmap(new Blob([bytes], { type: 'image/jpeg' }))
  try {
    const context = deps.context(canvas)
    if (context === null) throw new Error('The still canvas has no 2D context')
    context.drawImage(bitmap, 0, 0, still.width, still.height)
  } finally {
    bitmap.close()
  }
}

interface StillProps {
  projectId: string
  findingId: string
  still: LookStillView
  deps: LookDrawDeps
}

function LookStillCanvas({ projectId, findingId, still, deps }: StillProps): JSX.Element | null {
  const canvas = useRef<HTMLCanvasElement>(null)
  const [failed, setFailed] = useState(false)
  useEffect(() => {
    let live = true
    const draw = async (): Promise<void> => {
      const bytes = await fetchLookStill(projectId, findingId, still.artifactId)
      if (live && canvas.current !== null) await drawLookStill(canvas.current, bytes, still, deps)
    }
    draw().catch(() => live && setFailed(true))
    return () => {
      live = false
    }
  }, [projectId, findingId, still, deps])
  if (failed) return null
  return (
    <canvas
      ref={canvas}
      className="bench-look-still"
      width={still.width}
      height={still.height}
      data-at={still.at}
    />
  )
}

function LookNoteBody({
  projectId,
  note,
  deps
}: {
  projectId: string
  note: LookNoteView
  deps: LookDrawDeps
}): JSX.Element {
  const copy = BENCH_COPY.look.finding
  return (
    <>
      {note.stills.length > 0 && (
        <div className="bench-look-stills">
          {note.stills.slice(0, STILLS_SHOWN).map((still) => (
            <LookStillCanvas
              key={still.artifactId}
              projectId={projectId}
              findingId={note.findingId}
              still={still}
              deps={deps}
            />
          ))}
        </div>
      )}
      <p className="bench-look-heading">{copy.sees}</p>
      <p>{note.sees}</p>
      {note.what !== null && (
        <>
          <p className="bench-look-heading">{copy.what}</p>
          <p>{note.what}</p>
        </>
      )}
    </>
  )
}

interface LookStripProps {
  projectId: string
  findingId: string
  deps?: LookDrawDeps
}

export function LookStrip({
  projectId,
  findingId,
  deps = BROWSER_DRAW
}: LookStripProps): JSX.Element | null {
  const state = useLookNote(projectId, findingId)
  if (state.kind === 'failed') return null
  const copy = BENCH_COPY.look.finding
  return (
    <section className="bench-look-strip" aria-label={copy.label}>
      <p className="bench-look-label">{copy.label}</p>
      {state.kind === 'hidden' && <p className="bench-look-hidden">{copy.hidden}</p>}
      {state.kind === 'ready' && (
        <LookNoteBody projectId={projectId} note={state.note} deps={deps} />
      )}
    </section>
  )
}
