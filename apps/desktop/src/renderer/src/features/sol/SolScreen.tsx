// SOL page (design template): three columns — the caller's saved chats (grouped, with
// the usage card at the bottom), the chat column (the active chat's title, the pinned
// count, the SOL window opener, the thread and the composer), and the context column
// (instructions · files · pinned nodes · artifacts · last-turn manifest). ONE shared chat
// instance drives all three. Nothing here invents a number: the header count is the
// chat's pinned nodes, and the files are the project's real .solus entries.
import { useEffect } from 'react'
import { Button } from '../../components/ui/Button'
import { Mono } from '../../components/ui/Mono'
import { getDesktopSolBridge } from '../../lib/desktopBridge'
import { useWorkspaceStore } from '../../store/workspaceStore'
import { useSolusActions } from '../graph/solusActions'
import { useSolusConfig, type SolusState } from '../graph/useSolusConfig'
import { useFocusStore } from '../workspace/focusStore'
import { useShellStore, type MainScreen } from '../workspace/shellStore'
import { ChatsSidebar, UNTITLED } from './ChatsSidebar'
import type { CitationTarget } from './domainIds'
import { chatKey, selectPins, usePinnedContextStore } from './pinnedContextStore'
import { SolChat } from './SolChat'
import { SolRightPanel } from './SolRightPanel'
import { UsagePanel } from './UsagePanel'
import { useSolChat } from './useSolChat'
import { useSolConversations } from './useSolConversations'

export function SolScreen({
  onNavigate
}: {
  onNavigate: (screen: MainScreen) => void
}): React.JSX.Element {
  const project = useWorkspaceStore((s) => s.project)
  const projectId = project?.id ?? null
  const chat = useSolChat(projectId)
  const conversations = useSolConversations(projectId, chat.activeConversationId)
  const solus = useSolusConfig(projectId)
  const actions = useSolusActions(projectId, solus)
  const pins = usePinnedContextStore((s) => selectPins(s, projectId, chat.activeConversationId))
  // The first send created the conversation: pins made on the fresh chat follow it.
  const active = chat.activeConversationId
  useEffect(() => {
    if (projectId && active) usePinnedContextStore.getState().adoptConversation(projectId, active)
  }, [projectId, active])
  const unpin = (entityId: string): void => {
    if (projectId) usePinnedContextStore.getState().unpin(chatKey(projectId, active), entityId)
  }
  const upload = (file: File): void => {
    void actions.importFile('documentation', file)
  }
  const title = conversations.conversations.find((c) => c.id === active)?.title?.trim() || UNTITLED

  return (
    <div style={{ flex: 1, display: 'flex', minWidth: 0, minHeight: 0 }}>
      <ChatsSidebar
        projectId={projectId}
        activeConversationId={active}
        data={conversations}
        onSelect={chat.selectConversation}
        onNewChat={chat.startNewChat}
        footer={
          <UsagePanel
            creditsExhausted={chat.creditsExhausted}
            onOpenBilling={() => openBillingCredits(onNavigate)}
          />
        }
      />
      <div style={{ flex: 1, minWidth: 0, display: 'flex', flexDirection: 'column' }}>
        <SolHeader title={title} pinned={pins.length} />
        <SolChat
          projectId={projectId}
          layout="page"
          chat={chat}
          pinnedMentionIds={pins.map((pin) => pin.id)}
          onUpload={projectId ? upload : undefined}
          onAddNodeFromGraph={() => onNavigate('workspace')}
          onFocusEntity={(target) => openCitation(target, solus.sections, onNavigate)}
        />
      </div>
      {projectId && (
        <SolRightPanel
          projectId={projectId}
          chat={chat}
          solus={solus}
          pins={pins}
          onUnpin={unpin}
          onUpload={upload}
          onNavigate={onNavigate}
        />
      )}
    </div>
  )
}

/** A verified citation chip's surface (SOLUSDEV-321 P7): a finding opens the Live Bench's Findings
 *  dialog with that finding expanded (the shell carries it; the Bench takes it on mount); an
 *  entity focuses its node in the Workspace, and a `.solus` entry its own graph node, whose
 *  sidebar shows the entry. An
 *  entry this project's `.solus` does not hold opens the Workspace, where `.solus` lives, focusing
 *  nothing. */
export function openCitation(
  target: CitationTarget,
  sections: SolusState['sections'],
  onNavigate: (screen: MainScreen) => void
): void {
  if (target.kind === 'finding') {
    useShellStore.getState().requestBenchFinding(target.id)
    onNavigate('bench')
    return
  }
  const entityId = target.kind === 'entity' ? target.id : solusEntityId(sections, target)
  if (entityId) void useFocusStore.getState().focus(entityId)
  onNavigate('workspace')
}

/** The graph identity of the `.solus` entry a citation names, or null when it holds none. */
function solusEntityId(
  sections: SolusState['sections'],
  { section, id }: { section: string; id: string }
): string | null {
  const entry = Object.values(sections)
    .flat()
    .find((candidate) => candidate.section === section && candidate.id === id)
  return entry?.entity_id ?? null
}

function SolHeader({ title, pinned }: { title: string; pinned: number }): React.JSX.Element {
  // SOLUSDEV-252 S3 (wireflow §F): the summon-free way into the SOL window —
  // the path that still works where hotkeys cannot (Wayland). Electron only.
  const solBridge = getDesktopSolBridge()
  return (
    <div className="sol-page-head">
      <span className="sol-page-title">{title}</span>
      <Mono size={10} ls="0.08em">
        {pinned} NODE{pinned === 1 ? '' : 'S'} IN CONTEXT
      </Mono>
      <div style={{ flex: 1 }} />
      {solBridge && (
        <Button kind="ghost" size="sm" onClick={() => void solBridge.open()}>
          Open SOL window
        </Button>
      )}
    </div>
  )
}

/** SOLUSDEV-325: Add credits lands on Billing › Credits, highlighted. */
function openBillingCredits(onNavigate: (screen: MainScreen) => void): void {
  useShellStore.getState().requestBillingFocus('credits')
  onNavigate('billing')
}
