// SOLUSDEV-252 S5: a tool's artifact in the assistant row, after the trace.
//
// Bytes need the bearer (artifacts.md §4), so an `<img src={uri}>` would 401 —
// the card fetches through solApi, reads the Blob into a data: URL and shows it
// as an <img> (SOLUSDEV-330: not an object URL — the renderer CSP's img-src
// allows data: and never blob:). An <img> cannot run scripts inside an SVG, and the SVG text is
// never injected into the DOM (CLAUDE.md §7: model/tool output is untrusted).
// Titles and summaries render as React text nodes only.
//
// Filing is File → a small menu of the sections a person can write to, each
// saying what it holds; picking one files at once. It is idempotent by
// construction: `filedTo` lives on the store item, so a remount or a second
// click cannot create a second entry.
import { useEffect, useRef, useState } from 'react'
import { SECTION_LABELS } from '../graph/useSolusConfig'
import { SOLUS_WRITABLE_SECTIONS, type SolusSection } from '../../lib/api/resources'
import { ArtifactViewer } from './ArtifactViewer'
import { PdfViewer } from './PdfViewer'
import { fetchArtifactBlob } from './solApi'
import type { ChatArtifact } from './solChatStore'

export interface ArtifactCardProps {
  readonly projectId: string
  readonly artifact: ChatArtifact
  /** Rejects with the API's own error; the host marks `filedTo` on success. */
  readonly onFile: (section: SolusSection) => Promise<void>
}

/** What each writable section holds, in the words the menu shows under its name. */
const SECTION_HINTS: Readonly<Partial<Record<SolusSection, string>>> = {
  goals: 'What this project sets out to do',
  constraints: 'Rules, compliance, style and budgets',
  documentation: 'Datasheets, guides, references and decisions',
  errors: 'Faults seen and how they were fixed',
  environment: 'Hardware, software and machine setup'
}

/** The bytes as a data: URL typed by the artifact's own media type (a response
 *  without a usable Content-Type would otherwise not decode as an image). */
function dataUrlOf(blob: Blob, mediaType: string): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader()
    reader.onload = () =>
      typeof reader.result === 'string' ? resolve(reader.result) : reject(new Error('unread'))
    reader.onerror = () => reject(reader.error ?? new Error('unread'))
    reader.readAsDataURL(new Blob([blob], { type: mediaType }))
  })
}

/** The data: URL for an image artifact: null while loading, the URL, or false
 *  when the bytes could not be fetched. */
function useArtifactUrl(projectId: string, artifact: ChatArtifact): string | null | false {
  const [url, setUrl] = useState<string | null | false>(null)
  const { mediaType } = artifact
  const isImage = mediaType.startsWith('image/')
  useEffect(() => {
    if (!isImage) return
    let live = true
    fetchArtifactBlob(projectId, artifact.artifactId)
      .then((blob) => dataUrlOf(blob, mediaType))
      .then((dataUrl) => live && setUrl(dataUrl))
      .catch(() => live && setUrl(false))
    return () => {
      live = false
    }
  }, [projectId, artifact.artifactId, isImage, mediaType])
  return isImage ? url : false
}

function ArtifactBody({
  artifact,
  url
}: {
  artifact: ChatArtifact
  url: string | null | false
}): React.JSX.Element {
  if (!artifact.mediaType.startsWith('image/')) {
    return (
      <div className="sol-artifact-chip">
        <span>{artifact.title}</span>
        <span className="sol-artifact-type">{artifact.mediaType}</span>
      </div>
    )
  }
  if (url === null) return <div className="sol-artifact-note">loading…</div>
  if (url === false) return <div className="sol-artifact-note">Couldn’t load this image.</div>
  return <img className="sol-artifact-img" src={url} alt={artifact.title} />
}

/** The card's picture as the way into the viewer (SOLUSDEV-330); focus returns here on close. */
function OpenablePicture({
  projectId,
  artifact,
  url
}: {
  projectId: string
  artifact: ChatArtifact
  url: string
}): React.JSX.Element {
  const [open, setOpen] = useState(false)
  const trigger = useRef<HTMLButtonElement>(null)
  const label = artifact.modelEntityId
    ? `Open ${artifact.title} in 3D`
    : `Enlarge ${artifact.title}`
  return (
    <>
      <button
        ref={trigger}
        type="button"
        className="sol-artifact-open"
        aria-label={label}
        data-hint={artifact.modelEntityId ? 'Open in 3D' : 'Enlarge'}
        onClick={() => setOpen(true)}
      >
        <img className="sol-artifact-img" src={url} alt={artifact.title} />
      </button>
      {open && (
        <ArtifactViewer
          projectId={projectId}
          artifact={artifact}
          imageUrl={url}
          onClose={() => {
            setOpen(false)
            trigger.current?.focus()
          }}
        />
      )}
    </>
  )
}

/** SOLUSDEV-341: a PDF's card opens it in the same dialog; focus returns here on close. */
function OpenablePdf({
  projectId,
  artifact
}: {
  projectId: string
  artifact: ChatArtifact
}): React.JSX.Element {
  const [open, setOpen] = useState(false)
  const trigger = useRef<HTMLButtonElement>(null)
  return (
    <>
      <button
        ref={trigger}
        type="button"
        className="sol-artifact-chip sol-artifact-pdf"
        aria-label={`Open ${artifact.title}`}
        onClick={() => setOpen(true)}
      >
        <span>{artifact.title}</span>
        <span className="sol-artifact-type">PDF</span>
      </button>
      {open && (
        <PdfViewer
          projectId={projectId}
          artifact={artifact}
          onClose={() => {
            setOpen(false)
            trigger.current?.focus()
          }}
        />
      )}
    </>
  )
}

/** Arrow keys and the step each moves the menu focus. */
const MENU_STEPS: Readonly<Record<string, number>> = { ArrowDown: 1, ArrowUp: -1 }

/** The section menu under File: focus starts on the first item, arrows move
 *  (wrapping), Escape or a click outside closes it and hands focus back. */
function FileMenu({
  onPick,
  onClose
}: {
  onPick: (section: SolusSection) => void
  onClose: (refocus: boolean) => void
}): React.JSX.Element {
  const menu = useRef<HTMLDivElement>(null)
  useEffect(() => {
    menu.current?.querySelector<HTMLButtonElement>('[role="menuitem"]')?.focus()
    const outside = (event: MouseEvent): void => {
      const wrap = menu.current?.parentElement
      if (wrap && !wrap.contains(event.target as Node)) onClose(false)
    }
    document.addEventListener('mousedown', outside)
    return () => document.removeEventListener('mousedown', outside)
  }, [onClose])
  const move = (event: React.KeyboardEvent<HTMLButtonElement>, index: number): void => {
    if (event.key === 'Escape') {
      event.preventDefault()
      onClose(true)
      return
    }
    const step = MENU_STEPS[event.key]
    if (step === undefined) return
    event.preventDefault()
    const items = [
      ...(menu.current?.querySelectorAll<HTMLButtonElement>('[role="menuitem"]') ?? [])
    ]
    items[(index + step + items.length) % items.length]?.focus()
  }
  return (
    <div ref={menu} role="menu" aria-label="File to" className="sol-file-menu popover-in">
      {SOLUS_WRITABLE_SECTIONS.map((section, index) => (
        <button
          key={section}
          type="button"
          role="menuitem"
          className="sol-file-item"
          onKeyDown={(event) => move(event, index)}
          onClick={() => onPick(section)}
        >
          <span className="sol-file-name">{SECTION_LABELS[section]}</span>
          <span className="sol-file-hint">{SECTION_HINTS[section]}</span>
        </button>
      ))}
    </div>
  )
}

function FileRow({
  artifact,
  onFile
}: Pick<ArtifactCardProps, 'artifact' | 'onFile'>): React.JSX.Element | null {
  const [open, setOpen] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [kept, setKept] = useState(false)
  const trigger = useRef<HTMLButtonElement>(null)
  const close = useRef((refocus: boolean): void => {
    setOpen(false)
    if (refocus) trigger.current?.focus()
  }).current
  if (artifact.filedTo !== null) {
    return <div className="sol-artifact-note">Filed to {SECTION_LABELS[artifact.filedTo]}</div>
  }
  if (kept) return null
  const file = async (section: SolusSection): Promise<void> => {
    setOpen(false)
    setBusy(true)
    setError(null)
    try {
      await onFile(section)
    } catch (e) {
      setError(e instanceof Error ? e.message : 'That didn’t go through.')
    } finally {
      setBusy(false)
    }
  }
  return (
    <div className="sol-artifact-file">
      <div className="sol-file-wrap">
        <button
          ref={trigger}
          type="button"
          className="sol-region-ask sol-file-trigger"
          aria-haspopup="menu"
          aria-expanded={open}
          disabled={busy}
          onClick={() => setOpen((was) => !was)}
        >
          {busy ? 'Filing…' : 'File'}
          <span className="sol-file-caret" aria-hidden="true" />
        </button>
        {open && <FileMenu onPick={(section) => void file(section)} onClose={close} />}
      </div>
      <button type="button" className="sol-artifact-keep" onClick={() => setKept(true)}>
        Keep in chat
      </button>
      {error && <div className="sol-artifact-error">{error}</div>}
    </div>
  )
}

export function ArtifactCard({
  projectId,
  artifact,
  onFile
}: ArtifactCardProps): React.JSX.Element {
  const url = useArtifactUrl(projectId, artifact)
  return (
    <section
      id={`sol-artifact-${artifact.artifactId}`}
      className="sol-artifact-card"
      aria-label={`Artifact: ${artifact.title}`}
    >
      {artifact.mediaType === 'application/pdf' ? (
        <OpenablePdf projectId={projectId} artifact={artifact} />
      ) : typeof url === 'string' ? (
        <OpenablePicture projectId={projectId} artifact={artifact} url={url} />
      ) : (
        <ArtifactBody artifact={artifact} url={url} />
      )}
      {artifact.summary && <div className="sol-artifact-note">{artifact.summary}</div>}
      <FileRow artifact={artifact} onFile={onFile} />
    </section>
  )
}
