// SOLUSDEV-252 S5: a tool's artifact in the assistant row, after the trace.
//
// Bytes need the bearer (artifacts.md §4), so an `<img src={uri}>` would 401 —
// the card fetches through solApi, reads the Blob into a data: URL and shows it
// as an <img> (SOLUSDEV-330: not an object URL — the renderer CSP's img-src
// allows data: and never blob:). An <img> cannot run scripts inside an SVG, and the SVG text is
// never injected into the DOM (CLAUDE.md §7: model/tool output is untrusted).
// Titles and summaries render as React text nodes only.
//
// Filing ("File this to…?") is idempotent by construction: `filedTo` lives on
// the store item, so a remount or a second click cannot create a second entry.
import { useEffect, useState } from 'react'
import { Segmented } from '../../components/ui/Segmented'
import { SECTION_LABELS } from '../graph/useSolusConfig'
import { SOLUS_SECTIONS, type SolusSection } from '../../lib/api/resources'
import { fetchArtifactBlob } from './solApi'
import type { ChatArtifact } from './solChatStore'

export interface ArtifactCardProps {
  readonly projectId: string
  readonly artifact: ChatArtifact
  /** Rejects with the API's own error; the host marks `filedTo` on success. */
  readonly onFile: (section: SolusSection) => Promise<void>
}

const LABELS = SOLUS_SECTIONS.map((s) => SECTION_LABELS[s])
const sectionOf = (label: string): SolusSection =>
  SOLUS_SECTIONS[LABELS.indexOf(label)] ?? 'documentation'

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

function FileRow({
  artifact,
  onFile
}: Pick<ArtifactCardProps, 'artifact' | 'onFile'>): React.JSX.Element | null {
  const [section, setSection] = useState<SolusSection>('documentation')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [kept, setKept] = useState(false)
  if (artifact.filedTo !== null) {
    return <div className="sol-artifact-note">Filed to {SECTION_LABELS[artifact.filedTo]}</div>
  }
  if (kept) return null
  const file = async (): Promise<void> => {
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
      <span className="sol-artifact-note">File this to…?</span>
      <Segmented
        size="sm"
        ariaLabel="Section"
        options={LABELS}
        value={SECTION_LABELS[section]}
        onChange={(label) => setSection(sectionOf(label))}
      />
      <button type="button" className="sol-region-ask" disabled={busy} onClick={() => void file()}>
        {busy ? 'Filing…' : 'File'}
      </button>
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
      <ArtifactBody artifact={artifact} url={url} />
      {artifact.summary && <div className="sol-artifact-note">{artifact.summary}</div>}
      <FileRow artifact={artifact} onFile={onFile} />
    </section>
  )
}
