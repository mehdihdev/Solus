// SOLUSDEV-330 P2 — the widgets view (docs/wireflows/workspace.md §Widgets). The widget canvas
// moved here from Live Bench: a detail route of the shell, opened from the Live Bench card in the
// Workspace graph, never persisted; Back returns to the Workspace. A 32 px header (Back, the
// title) and the canvas host, embedded, below it. The active sessions are polled only while
// this view is mounted; the Live Bench widget in it reads over REST.
import { useCallback } from 'react'
import type { Focus } from '@solus/shared-types'
import { Icons } from '../../../components/ui/icons.constants'
import { useWorkspaceStore } from '../../../store/workspaceStore'
import { useActiveBenchSessions } from '../../bench/useActiveBenchSessions'
import { useFocusStore } from '../focusStore'
import type { MainScreen } from '../shellStore'
import { useSharedFocus } from '../useSharedFocus'
import { BenchCanvasHost } from './BenchCanvasHost'

export interface WorkspaceWidgetsViewProps {
  readonly onBack: () => void
  /** Shell navigation for the picker's "Browse the Store". */
  readonly onNavigate?: (screen: MainScreen) => void
}

const VIEW_COPY = {
  back: 'Back',
  title: 'Widgets',
  noProject: 'Open a project to see its widgets.'
} as const

const COLUMN_STYLE: React.CSSProperties = {
  flex: 1,
  display: 'flex',
  flexDirection: 'column',
  minWidth: 0,
  minHeight: 0,
  background: 'var(--bg)',
  color: 'var(--tx)'
}

const HEADER_STYLE: React.CSSProperties = {
  height: 32,
  flexShrink: 0,
  display: 'flex',
  alignItems: 'center',
  gap: 12,
  padding: '0 12px',
  borderBottom: '1px solid var(--bd)'
}

const BACK_STYLE: React.CSSProperties = {
  display: 'inline-flex',
  alignItems: 'center',
  gap: 6,
  padding: 0,
  border: 'none',
  background: 'transparent',
  font: 'inherit',
  fontSize: 12.5,
  color: 'var(--mut)',
  cursor: 'pointer'
}

const BODY_STYLE: React.CSSProperties = {
  flex: 1,
  minHeight: 0,
  overflow: 'auto',
  display: 'flex',
  flexDirection: 'column'
}

/** The way back: the chevron points left. */
const CHEVRON_LEFT_STYLE: React.CSSProperties = { transform: 'rotate(180deg)' }

function WidgetsHeader({ onBack }: Pick<WorkspaceWidgetsViewProps, 'onBack'>): React.JSX.Element {
  return (
    <div style={HEADER_STYLE}>
      <button type="button" style={BACK_STYLE} onClick={onBack}>
        <Icons.chevronRight size={13} style={CHEVRON_LEFT_STYLE} />
        {VIEW_COPY.back}
      </button>
      <h2 style={{ margin: 0, fontSize: 13, fontWeight: 600, color: 'var(--tx)' }}>
        {VIEW_COPY.title}
      </h2>
    </div>
  )
}

function WidgetsCanvas({
  projectId,
  onNavigate
}: {
  readonly projectId: string
  readonly onNavigate?: (screen: MainScreen) => void
}): React.JSX.Element {
  const focus = useSharedFocus()
  const sessions = useActiveBenchSessions(projectId, true)
  const onFocusChange = useCallback((next: Focus | null): void => {
    if (next) void useFocusStore.getState().focus(next.entity.entityId)
  }, [])
  return (
    <BenchCanvasHost
      projectId={projectId}
      focus={focus}
      onFocusChange={onFocusChange}
      sessions={sessions}
      onNavigate={onNavigate}
      embedded
    />
  )
}

export function WorkspaceWidgetsView({
  onBack,
  onNavigate
}: WorkspaceWidgetsViewProps): React.JSX.Element {
  const projectId = useWorkspaceStore((s) => s.project?.id ?? null)
  return (
    <div style={COLUMN_STYLE}>
      <WidgetsHeader onBack={onBack} />
      <div style={BODY_STYLE}>
        {projectId === null ? (
          <p style={{ margin: 0, padding: 16, fontSize: 12.5, color: 'var(--mut)' }}>
            {VIEW_COPY.noProject}
          </p>
        ) : (
          <WidgetsCanvas projectId={projectId} onNavigate={onNavigate} />
        )}
      </div>
    </div>
  )
}
