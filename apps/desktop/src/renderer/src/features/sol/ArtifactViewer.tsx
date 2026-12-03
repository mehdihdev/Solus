// SOLUSDEV-330: a SOL picture, opened. A 3D board render opens the orbit viewer on the model the
// person's own companion exports (`requestBoardModel`); any other picture opens a flat view to move
// and zoom. A dialog over the chat: Escape, Close or a click outside closes it and the card's
// picture gets focus back. Titles render as text only (model and tool output are untrusted).
import { useEffect, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { BoardModelView } from './BoardModelView'
import { MAX_MODEL_BYTES, glbHasImages, isGlb } from './boardModel'
import { fetchArtifactBlob, requestBoardModel } from './solApi'
import type { ChatArtifact } from './solChatStore'

interface ArtifactViewerProps {
  readonly projectId: string
  readonly artifact: ChatArtifact
  /** The picture the card already shows (a data: URL). */
  readonly imageUrl: string
  readonly onClose: () => void
}

type ModelState =
  | { kind: 'loading' }
  | { kind: 'ready'; model: ArrayBuffer }
  | { kind: 'error'; message: string }

/** The board model for `entityId`: exported by the person's companion, fetched, header-checked. */
function useBoardModel(projectId: string, entityId: string): ModelState {
  const [state, setState] = useState<ModelState>({ kind: 'loading' })
  useEffect(() => {
    let live = true
    requestBoardModel(projectId, entityId)
      .then(({ artifactId }) =>
        fetchArtifactBlob(projectId, artifactId, { maxBytes: MAX_MODEL_BYTES })
      )
      .then((blob) => blob.arrayBuffer())
      .then((model) => {
        if (!live) return
        setState(
          isGlb(model) && !glbHasImages(model)
            ? { kind: 'ready', model }
            : { kind: 'error', message: 'The exported board was not a readable 3D model.' }
        )
      })
      .catch((e: unknown) => {
        if (live) {
          const message =
            e instanceof Error && e.message ? e.message : 'The board model did not arrive.'
          setState({ kind: 'error', message })
        }
      })
    return () => {
      live = false
    }
  }, [projectId, entityId])
  return state
}

function ModelStage({
  projectId,
  entityId,
  title,
  resetKey
}: {
  projectId: string
  entityId: string
  title: string
  resetKey: number
}): React.JSX.Element {
  const state = useBoardModel(projectId, entityId)
  if (state.kind === 'loading') {
    return <p className="sol-viewer-note">Exporting the board from KiCad on your computer…</p>
  }
  if (state.kind === 'error') return <p className="sol-viewer-note">{state.message}</p>
  return <BoardModelView model={state.model} title={title} resetKey={resetKey} />
}

const MIN_ZOOM = 0.5
const MAX_ZOOM = 8

/** A flat picture to move (drag) and zoom (scroll, toward the pointer). Reset by remounting. */
function FlatStage({ url, title }: { url: string; title: string }): React.JSX.Element {
  const [view, setView] = useState({ zoom: 1, x: 0, y: 0 })
  const drag = useRef<{ x: number; y: number } | null>(null)
  return (
    <div
      className="sol-viewer-flat"
      onWheel={(event) => {
        const box = event.currentTarget.getBoundingClientRect()
        const px = event.clientX - box.left - box.width / 2
        const py = event.clientY - box.top - box.height / 2
        setView((was) => {
          const zoom = Math.min(
            MAX_ZOOM,
            Math.max(MIN_ZOOM, was.zoom * Math.exp(-event.deltaY / 400))
          )
          const k = zoom / was.zoom
          return { zoom, x: px - (px - was.x) * k, y: py - (py - was.y) * k }
        })
      }}
      onPointerDown={(event) => {
        event.currentTarget.setPointerCapture?.(event.pointerId)
        drag.current = { x: event.clientX, y: event.clientY }
      }}
      onPointerMove={(event) => {
        const from = drag.current
        if (!from) return
        drag.current = { x: event.clientX, y: event.clientY }
        setView((was) => ({
          ...was,
          x: was.x + event.clientX - from.x,
          y: was.y + event.clientY - from.y
        }))
      }}
      onPointerUp={() => (drag.current = null)}
      onPointerCancel={() => (drag.current = null)}
      onDoubleClick={() => setView({ zoom: 1, x: 0, y: 0 })}
    >
      <img
        src={url}
        alt={title}
        draggable={false}
        style={{ transform: `translate(${view.x}px, ${view.y}px) scale(${view.zoom})` }}
      />
    </div>
  )
}

export function ArtifactViewer({
  projectId,
  artifact,
  imageUrl,
  onClose
}: ArtifactViewerProps): React.JSX.Element {
  const close = useRef<HTMLButtonElement>(null)
  const [resetKey, setResetKey] = useState(0)
  const model = artifact.modelEntityId
  useEffect(() => close.current?.focus(), [])
  return createPortal(
    <div
      className="sol-viewer-backdrop"
      onMouseDown={(event) => event.target === event.currentTarget && onClose()}
    >
      <div
        role="dialog"
        aria-modal="true"
        aria-label={artifact.title}
        className="sol-viewer popover-in"
        onKeyDown={(event) => {
          if (event.key === 'Escape') {
            event.stopPropagation()
            onClose()
          }
        }}
      >
        <header className="sol-viewer-head">
          <span className="sol-viewer-title">{artifact.title}</span>
          <span className="sol-viewer-hint">
            {model
              ? 'Drag to turn it, right-drag to move it, scroll to zoom.'
              : 'Drag to move it, scroll to zoom.'}
          </span>
          <button
            type="button"
            className="sol-region-ask"
            onClick={() => setResetKey((k) => k + 1)}
          >
            Reset view
          </button>
          <button ref={close} type="button" className="sol-region-ask" onClick={onClose}>
            Close
          </button>
        </header>
        <div className="sol-viewer-stage">
          {model ? (
            <ModelStage
              projectId={projectId}
              entityId={model}
              title={artifact.title}
              resetKey={resetKey}
            />
          ) : (
            <FlatStage key={resetKey} url={imageUrl} title={artifact.title} />
          )}
        </div>
      </div>
    </div>,
    document.body
  )
}
