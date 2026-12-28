// SOLX-02 / SOLUSDEV-252 S3: the SOL chat surface — one component for the SOL
// window (`panel`) and the full SolScreen page. Consolidates SOL-04/05/06.
//
// SOL-02 obligations pinned by SolChat.test.tsx:
// - citations render from the message event's STRUCTURED array in a dedicated
//   region: plain text spans, never linkified, each display-capped (~64 chars),
//   never parsed out of prose;
// - the tool steps (ThinkingBlock) show tool name + ok/error and each step's args as TEXT — only
//   the server-redacted copy, cut to display size at the parse boundary (solStream);
// - model text renders as markdown through SolMarkdown, which emits React
//   elements only (no HTML injection path — raw HTML is skipped, links are
//   inert, images dropped; pinned by Markdown.test.tsx).
import { Fragment, memo, useCallback, useMemo, useRef, useState } from 'react'
import { Mono } from '../../components/ui/Mono'
import { SolusLogo } from '../../components/ui/SolusLogo'
import { DomainDot } from './domainDot'
import { citationDomain, citationTarget, type CitationTarget } from './domainIds'
import { ReasoningBlock } from './ReasoningBlock'
import { ThinkingBlock } from './ThinkingBlock'
import { UserRow } from './UserRow'
import { replyGrowth } from './thinking'
import { useFollowStream } from './useFollowStream'
import { pageAnchors } from './pageAnchors'
import { ArtifactCard } from './ArtifactCard'
import { ChatCard } from './ChatCard'
import { ConfirmationCard, type ConfirmationDecision } from './ConfirmationCard'
import { commandHeader } from './commandCard'
import { PlanCard } from './PlanCard'
import { AutoRunsView } from './AutoRunRow'
import { ResearchPills } from './ResearchPills'
import { AnswerSourceBadge } from './AnswerSourceBadge'
import { BudgetNotice } from './BudgetNotice'
import { CommandOutput } from './CommandOutput'
import { DriveStrip } from './DriveStrip'
import { isDriveTool } from './driveProgress'
import { ProcessStrip } from './ProcessStrip'
import { CommandApprovalContext, useCommandShortcut } from './commandHotkey'
import { Composer, type ComposerSend } from './Composer'
import { PillPanel } from './PillPanel'
import { newestPendingCommand, PillTakeover, useTakeoverFocusReturn } from './PillTakeover'
import { SolMarkdown } from './Markdown'
import type { CitePills } from './citeText'
import { ASK_WHAT_IS_THIS, RegionCard } from './RegionCard'
import type { PendingConfirmation } from '../../lib/api/solStream'
import type { SolScreenshot } from './solApi'
import type { SolRegionPayload } from '../../../../main/sol-window/solWindow'
import {
  regionToScreenshot,
  SOL_SEND_MODE,
  takeSummonScreenshot,
  useSolWindowStore
} from './solWindowStore'
import { ReportDialog } from './ReportDialog'
import { useSolChat, type ChatArtifact, type ChatItem, type SolChat } from './useSolChat'
import { useBenchFindingFocusStore } from '../bench/findings/benchFindingFocusStore'
import { FindingTag } from '../bench/findings/FindingTag'

const CITATION_DISPLAY_CAP = 64

/** The message the plan's "Show me how instead" sends, in Guide mode. */
const SHOW_ME_HOW = 'Show me how to do that myself, step by step, instead of doing it for me.'

/** Display ceiling on the citations region (SEC-M5). */
const MAX_CITATIONS = 12

function capCitation(token: string): string {
  return token.length > CITATION_DISPLAY_CAP
    ? `${token.slice(0, CITATION_DISPLAY_CAP - 1)}…`
    : token
}

const MUTED: React.CSSProperties = { fontSize: 11, color: 'var(--mut)' }

/** Height the citations region will take (rule + label + one row of chips), reserved
 *  under a streaming reply so the body does not jump when citations land (S2). */
const CITATIONS_RESERVE_PX = 52

/** A reply with nothing to show yet: a quiet note until the first thought or step arrives, when
 *  the Thinking block takes over (SOLUSDEV-326). */
function WaitingNote({ item }: { item: ChatItem }): React.JSX.Element | null {
  const waiting = item.pending && !item.thinking && item.trace.length === 0
  // The same shimmering label the Thinking block opens with, so nothing jumps when it takes over.
  return waiting ? (
    <div className="sol-thinking-live" style={{ display: 'inline-block', fontSize: 11.5 }}>
      Thinking…
    </div>
  ) : null
}

/** SOLUSDEV-252 S5: what a tool produced, each with its File / Keep in chat row. */
function ArtifactsView({
  artifacts,
  projectId,
  onFile
}: {
  artifacts: readonly ChatArtifact[]
  projectId: string
  onFile: SolChat['fileArtifact']
}): React.JSX.Element | null {
  if (artifacts.length === 0) return null
  return (
    <>
      {artifacts.map((artifact) => (
        <ArtifactCard
          key={artifact.artifactId}
          projectId={projectId}
          artifact={artifact}
          onFile={(section) => onFile(artifact.artifactId, section)}
        />
      ))}
    </>
  )
}

const CHIP: React.CSSProperties = {
  display: 'inline-flex',
  alignItems: 'center',
  gap: 5,
  fontFamily: 'var(--font-mono)',
  fontSize: 10.5,
  color: 'var(--mut)',
  background: 'var(--sur2)',
  border: '1px solid var(--bd)',
  borderRadius: 999,
  padding: '2px 8px'
}

/** The reply's prose, with each verified, named citation as a pill in place (SOLUSDEV-330). */
function ReplyText({
  item,
  onFocusEntity
}: {
  item: ChatItem
  onFocusEntity?: (target: CitationTarget) => void
}): React.JSX.Element {
  const pills = useMemo<CitePills>(
    () => ({
      citations: item.citations,
      labels: item.citationLabels ?? {},
      onFocus: onFocusEntity
        ? (token: string) => {
            const target = citationTarget(token)
            if (target) onFocusEntity(target)
          }
        : undefined
    }),
    [item.citations, item.citationLabels, onFocusEntity]
  )
  return <SolMarkdown content={item.content} pills={pills} />
}

/** A chip's words: the token's graph name when the message named it, else the capped token. */
function chipText(token: string, label: string | undefined): string {
  return label ?? capCitation(token)
}

/** The token inside a tagged finding's chip: the chip's own look is the pill around it. */
const CHIP_TOKEN: React.CSSProperties = {
  display: 'inline-flex',
  alignItems: 'center',
  gap: 5,
  font: 'inherit',
  color: 'inherit',
  background: 'none',
  border: 0,
  padding: 0
}

/** One provenance chip: a button where it opens the surface it names, plain text elsewhere. It
 *  reads as the token's graph name when the message named it (SOLUSDEV-330), else the token. A
 *  finding the bench has tagged (SOLUSDEV-330) shows its tag before the token; the chip is then
 *  a pill holding the tag and the token side by side, since a button cannot hold another. The tag
 *  does the bench's tag jump where the host gives one; elsewhere it opens the finding. */
function CitationChip({
  token,
  label,
  onFocusEntity,
  onJumpFinding
}: {
  token: string
  label?: string
  onFocusEntity?: (target: CitationTarget) => void
  onJumpFinding?: (findingId: string) => void
}): React.JSX.Element {
  const cited = citationTarget(token)
  const findingId = cited?.kind === 'finding' ? cited.id : null
  const tagged = useBenchFindingFocusStore((s) => findingId !== null && s.tags.has(findingId))
  const open = onFocusEntity && cited ? (): void => onFocusEntity(cited) : undefined
  const body = (
    <>
      <DomainDot d={citationDomain(token)} size={5} />
      {chipText(token, label)}
    </>
  )
  if (findingId !== null && tagged) {
    return (
      <span style={CHIP}>
        <FindingTag findingId={findingId} onJump={onJumpFinding ?? open} />
        {open ? (
          <button
            type="button"
            className="interactive"
            style={{ ...CHIP_TOKEN, cursor: 'pointer' }}
            onClick={open}
          >
            {body}
          </button>
        ) : (
          <span style={CHIP_TOKEN}>{body}</span>
        )}
      </span>
    )
  }
  return open ? (
    <button
      type="button"
      className="interactive"
      style={{ ...CHIP, cursor: 'pointer' }}
      onClick={open}
    >
      {body}
    </button>
  ) : (
    <span style={CHIP}>{body}</span>
  )
}

/** Provenance chips (design template), behind a quiet "N sources" toggle: each token's graph name
 *  when the message named it, else the raw `[connector:ref]` token; a domain dot when
 *  the connector maps to one, and — on the page, for `[entity:id]`, `[finding:id]` and
 *  `[solus:section:id]` (SOLUSDEV-321 P7) — a jump to the surface it names. */
function CitationsView({
  citations,
  labels,
  page,
  onFocusEntity,
  onJumpFinding
}: {
  citations: readonly string[]
  labels?: Readonly<Record<string, string>>
  page: boolean
  onFocusEntity?: (target: CitationTarget) => void
  onJumpFinding?: (findingId: string) => void
}): React.JSX.Element | null {
  const [open, setOpen] = useState(false)
  if (citations.length === 0) return null
  const count = `${citations.length} ${citations.length === 1 ? 'source' : 'sources'}`
  return (
    <div
      data-testid="citations-region"
      style={{ marginTop: 8, borderTop: page ? 0 : '1px solid var(--bd)', paddingTop: 6 }}
    >
      {/* SOLUSDEV-330: tucked away until asked for; the names already sit in the prose. */}
      <button
        type="button"
        className="sol-sources-toggle"
        aria-expanded={open}
        onClick={() => setOpen((was) => !was)}
      >
        {count}
      </button>
      {open && (
        <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6, marginTop: 6 }}>
          {citations.slice(0, MAX_CITATIONS).map((token, i) => (
            <CitationChip
              key={`${token}-${i}`}
              token={token}
              label={labels?.[token]}
              onFocusEntity={onFocusEntity}
              onJumpFinding={onJumpFinding}
            />
          ))}
        </div>
      )}
    </div>
  )
}

/** One parked action's card, with a decide callback that is stable for as long
 *  as the card and the surface's decide are, so the card's keyboard approver is
 *  not re-registered on every transcript render (SOLUSDEV-317). */
function ParkedConfirmation({
  pending,
  onDecide,
  onAnswer
}: {
  pending: PendingConfirmation
  onDecide: SolChat['decide']
  onAnswer: SolChat['answer']
}): React.JSX.Element {
  const { confirmationId, card } = pending
  const decide = useCallback(
    (decision: ConfirmationDecision) => onDecide(confirmationId, decision),
    [onDecide, confirmationId]
  )
  // SOLUSDEV-326: a row with a Solus-authored card shows the card's own copy and buttons.
  if (card) {
    return (
      <ChatCard
        pending={{ ...pending, card }}
        onDecide={decide}
        onAnswer={(choice, text) => onAnswer(confirmationId, choice, text)}
      />
    )
  }
  return <ConfirmationCard pending={pending} onDecide={decide} />
}

/** How a surface shows a message's parked rows. */
interface CardRules {
  onDecide: SolChat['decide']
  onAnswer: SolChat['answer']
  /** SOLUSDEV-319 (pill): given, non-command approvals render as one PlanCard. */
  onShowMe?: () => void
  /** SOLUSDEV-326: the page has a card slot, so rows that carry a card stay out of the thread. */
  cardsInSlot?: boolean
}

/** One card per parked action. A turn can park several since SOLUSDEV-168,
 *  and each is approved on its own — approving a batch would suspend the
 *  staleness re-check that makes "what you saw is what runs" true. The pill
 *  (SOLUSDEV-319) groups the non-command ones into a PlanCard that still
 *  decides them one by one; its command cards take over the pill instead
 *  (PillTakeover), so the thread does not show them. */
function Confirmations({
  confirmations,
  reasoning,
  rules
}: {
  confirmations: readonly PendingConfirmation[]
  /** SOLUSDEV-321 P7: each proposal's reasoning, hung on its own card. */
  reasoning: ChatItem['reasoning']
  rules: CardRules
}): React.JSX.Element {
  const { onDecide, onAnswer, onShowMe } = rules
  const pill = onShowMe !== undefined
  // SOLUSDEV-326: a row with a card is never batched into the plan — it keeps its own card —
  // and on a page with a card slot it is the slot's. A row with no card can never reach a slot
  // (the open-card route skips it), so it always stays here, where it can be decided.
  const planned = pill ? confirmations.filter((c) => commandHeader(c) === null && !c.card) : []
  const shown = pill ? confirmations.filter((c) => c.card) : confirmations
  const cards = rules.cardsInSlot ? shown.filter((c) => !c.card) : shown
  return (
    <>
      {planned.map((step) => (
        <ReasoningBlock
          key={step.confirmationId}
          reasoning={reasoning}
          confirmationId={step.confirmationId}
        />
      ))}
      {planned.length > 0 && onShowMe && (
        <PlanCard steps={planned} onDecide={onDecide} onShowMe={onShowMe} />
      )}
      {cards.map((confirmation) => (
        <Fragment key={confirmation.confirmationId}>
          <ReasoningBlock reasoning={reasoning} confirmationId={confirmation.confirmationId} />
          <ParkedConfirmation pending={confirmation} onDecide={onDecide} onAnswer={onAnswer} />
        </Fragment>
      ))}
    </>
  )
}

// memo (S2): a token patch replaces ONE ChatItem immutably, so every other row
// keeps its `item` identity and skips the render. `onDecide` is stable from
// useSolChat. `settled` rows (not the last, not streaming) also opt into CSS
// content-visibility (main.css .sol-msg-settled) so a long transcript is not
// laid out or painted off-screen — native virtualisation, no library.
// ponytail: a windowing library only if a measured long transcript still stutters.
const MessageRow = memo(function MessageRow({
  item,
  projectId,
  rules,
  onFile,
  settled,
  page,
  onFocusEntity,
  onJumpFinding
}: {
  item: ChatItem
  projectId: string
  /** Stable for as long as the surface's callbacks are (useCardRules), so rows stay memoised. */
  rules: CardRules
  onFile: SolChat['fileArtifact']
  settled: boolean
  page: boolean
  onFocusEntity?: (target: CitationTarget) => void
  onJumpFinding?: (findingId: string) => void
}): React.JSX.Element {
  const rowClass = settled ? 'sol-msg-in sol-msg-settled' : 'sol-msg-in'
  if (item.role === 'user') return <UserRow item={item} rowClass={rowClass} page={page} />
  if (item.role === 'tool') {
    return (
      <div
        className={rowClass}
        style={{ ...MUTED, fontFamily: 'var(--font-mono)', fontSize: 10.5 }}
      >
        {item.content}
      </div>
    )
  }
  const confirmations = item.confirmations
  const body = (
    <>
      {/* SOLUSDEV-326: the thought summary and tool steps, live, then folded. */}
      <ThinkingBlock item={item} />
      <ArtifactsView artifacts={item.artifacts ?? []} projectId={projectId} onFile={onFile} />
      {/* SOLUSDEV-317 §10.1: Build-mode commands that ran without a card. */}
      <AutoRunsView runs={item.autoRuns} />
      {item.content ? (
        <ReplyText item={item} onFocusEntity={onFocusEntity} />
      ) : (
        <WaitingNote item={item} />
      )}
      <BudgetNotice budget={item.budgetReached} />
      {item.error && <div style={{ ...MUTED, color: 'var(--err)' }}>{item.error}</div>}
      <AnswerSourceBadge answer={item.answerSource} />
      <ResearchPills research={item.researchSources} projectId={projectId} />
      {/* CTR-03: a destructive action is parked, not executed, until this user
          approves the concrete diff shown here (CLAUDE.md §7). */}
      <Confirmations confirmations={confirmations} reasoning={item.reasoning} rules={rules} />
      {/* SOLUSDEV-317: an approved command's output, live while it runs and
          kept with its exit status after the card is gone. */}
      {/* SOLUSDEV-319: a drive.step shows the A3 strip instead, while it runs. */}
      {(item.commandRuns ?? []).map((run) =>
        isDriveTool(run.tool) ? (
          <DriveStrip key={run.confirmationId} run={run} trace={item.trace} />
        ) : (
          <CommandOutput key={run.confirmationId} run={run} />
        )
      )}
      {/* Space for the citations is held while the reply streams, so their
          arrival with the closing `message` frame extends nothing above. */}
      <div style={{ minHeight: item.pending ? CITATIONS_RESERVE_PX : undefined }}>
        <CitationsView
          citations={item.citations}
          labels={item.citationLabels}
          page={page}
          onFocusEntity={onFocusEntity}
          onJumpFinding={onJumpFinding}
        />
      </div>
    </>
  )
  return (
    <AssistantFrame page={page} rowClass={rowClass}>
      {body}
    </AssistantFrame>
  )
})

/** Page (design template): the Solus mark in a gutter and a mono SOL label; the window
 *  and the pill keep their compact rows. */
function AssistantFrame({
  page,
  rowClass,
  children
}: {
  page: boolean
  rowClass: string
  children: React.ReactNode
}): React.JSX.Element {
  if (!page) {
    return (
      <div className={rowClass} data-role="sol" style={{ alignSelf: 'stretch', maxWidth: '95%' }}>
        {children}
      </div>
    )
  }
  return (
    <div className={rowClass} style={{ alignSelf: 'stretch', display: 'flex', gap: 12 }}>
      <div style={{ flex: 'none', paddingTop: 2 }} aria-hidden="true">
        <SolusLogo size={18} />
      </div>
      <div style={{ flex: 1, minWidth: 0, display: 'flex', flexDirection: 'column', gap: 6 }}>
        <Mono size={10} ls="0.08em">
          SOL
        </Mono>
        <div style={{ fontSize: 13, lineHeight: 1.6 }}>{children}</div>
      </div>
    </div>
  )
}

/** The thread's box: the page's wide column, or the window's. */
function listStyle(page: boolean): React.CSSProperties {
  const base: React.CSSProperties = {
    flex: 1,
    minHeight: 0,
    overflowY: 'auto',
    display: 'flex',
    flexDirection: 'column'
  }
  return page
    ? { ...base, gap: 20, padding: '24px 24px', width: '100%', boxSizing: 'border-box' }
    : { ...base, gap: 10, padding: 12 }
}

function MessageList({
  chat,
  projectId,
  page,
  rules,
  onFocusEntity,
  onJumpFinding,
  emptyState
}: {
  chat: SolChat
  projectId: string
  page: boolean
  rules: CardRules
  onFocusEntity?: (target: CitationTarget) => void
  onJumpFinding?: (findingId: string) => void
  emptyState?: React.ReactNode
}): React.JSX.Element {
  const listRef = useRef<HTMLDivElement>(null)
  const count = chat.items.length
  // A notice line is Solus's, not the person's: it never pulls a reader back down.
  const notices = useMemo(() => chat.items.filter((m) => m.kind === 'notice').length, [chat.items])
  // Streamed tokens grow an item's CONTENT without changing the item count, so
  // the follow signal must track how much the reply grew, not just rows — the old
  // count-only dep is why replies ran off-screen mid-stream. Only the LAST
  // row ever grows (the streaming reply); its text, thought and steps (SOLUSDEV-326)
  // are the whole signal.
  const follow = useFollowStream(
    listRef,
    count - notices,
    count ? replyGrowth(chat.items[count - 1]) : 0
  )
  return (
    <div
      ref={listRef}
      onScroll={follow.onScroll}
      onWheel={follow.onWheel}
      onKeyDown={follow.onKeyDown}
      onPointerDown={(event) => {
        if (event.target === event.currentTarget) follow.onPointerDown()
      }}
      className="sol-thread"
      style={listStyle(page)}
    >
      {chat.status === 'offline' && <Mono size={9.5}>SOL HISTORY UNAVAILABLE — OFFLINE</Mono>}
      {chat.status === 'ready' &&
        count === 0 &&
        (emptyState ?? (
          <div style={{ ...MUTED, textAlign: 'center', padding: '18px 8px' }}>
            Ask SOL about your robot — it answers with evidence from the graph.
          </div>
        ))}
      {chat.items.map((item, i) => (
        <MessageRow
          key={item.id}
          item={item}
          projectId={projectId}
          rules={rules}
          onFile={chat.fileArtifact}
          settled={i < count - 1 && !item.pending}
          page={page}
          onFocusEntity={onFocusEntity}
          onJumpFinding={onJumpFinding}
        />
      ))}
    </div>
  )
}

export interface SolChatProps {
  projectId: string | null
  /** 'panel' fills a column; 'page' is the SolScreen column; 'pill' is the
   *  SOLUSDEV-319 Ember Pill (panel above, bar below); 'sidebar' is the SOLUSDEV-327 docked
   *  panel — compact rows like 'panel', but it sends the page's anchors (focus, pins). */
  layout?: 'panel' | 'page' | 'pill' | 'sidebar'
  /** Pill only: the footer's leading/trailing slots. */
  pillFooterStart?: React.ReactNode
  pillFooterEnd?: React.ReactNode
  /** SOLUSDEV-233: a shared chat instance (the SOL page drives the sidebar and
   *  context panel from the same one). Omitted, the surface owns its own. */
  chat?: SolChat
  /** Page: the chat's pinned nodes, sent as `pins` with every send and counted in the header
   *  (SOLUSDEV-321 P0-T3). Only the page also sends the workspace focus: the window and the
   *  pill are their own renderer with neither. */
  pinnedMentionIds?: readonly string[]
  /** Page: the attach menu's two paths. Absent ⇒ no "+" button. */
  onUpload?: (file: File) => void
  onAddNodeFromGraph?: () => void
  /** Page: a verified citation chip opens the surface it names (`citationTarget`, P7). */
  onFocusEntity?: (target: CitationTarget) => void
  /** Sidebar on the Live Bench: a finding's tag in a chip does the bench's tag jump (live-bench.md
   *  §10). Absent, the tag opens the finding like its token. Keep it stable: rows are memoised. */
  onJumpFinding?: (findingId: string) => void
  /** SOLUSDEV-326: the host page has a card slot — rows that carry a card stay out of the thread. */
  cardsInSlot?: boolean
  /** Whether the running-processes strip shows. A surface that forces confirmation on its turns
   *  shows none: a process wake goes straight to the store (wakeTurn), past that. Omitted, the
   *  strip shows unless the host has a card slot (SOLUSDEV-326); the Live Bench forces with no
   *  slot and turns it off itself (SOLUSDEV-330). */
  processStrip?: boolean
  /** Sidebar: what an empty conversation shows (the screen's greeting and chips). */
  emptyState?: React.ReactNode
  /** Sidebar: the composer's per-screen placeholder. */
  placeholder?: string
}

/** The circled region (SOL window only — main pushes it to that renderer).
 *  Attached to exactly ONE send, then dropped from memory (sol-window.md §8) —
 *  but only once that turn settled clean: a failed send keeps it attached so
 *  the person can retry (FIX-2-R M3). A region circled meanwhile is not ours. */
function useRegionSend(
  chat: SolChat,
  pageAnchorIds: readonly string[] | null
): {
  region: SolRegionPayload | null
  clearRegion: () => void
  sendWithRegion: ComposerSend
} {
  const region = useSolWindowStore((s) => s.region)
  const clearRegion = useSolWindowStore((s) => s.clearRegion)
  const sendWithRegion: ComposerSend = (text, mentions) => {
    const anchors = pageAnchorIds ? pageAnchors(pageAnchorIds) : {}
    // A circled region wins; otherwise the picture taken at summon (SOLUSDEV-324).
    const pixels: Promise<SolScreenshot | undefined> = region
      ? Promise.resolve(regionToScreenshot(region))
      : takeSummonScreenshot()
    void pixels
      .then((screenshot) => chat.send(text, SOL_SEND_MODE, mentions, false, screenshot, anchors))
      .then((ok) => {
        if (ok && region && useSolWindowStore.getState().region === region) clearRegion()
      })
  }
  return { region, clearRegion, sendWithRegion }
}

/** SOLUSDEV-319: the plan's "Show me how instead" — declined, now teach it. */
function useShowMeHow(chat: SolChat): () => void {
  return useCallback(() => {
    void chat.send(SHOW_ME_HOW, 'guide', [], false, undefined)
  }, [chat])
}

interface SurfaceParts {
  layout: NonNullable<SolChatProps['layout']>
  shortcut: ReturnType<typeof useCommandShortcut>
  thread: React.ReactNode
  hasThread: boolean
  regionCard: React.ReactNode
  strip: React.ReactNode
  composer: React.ReactNode
  /** Pill: the pending command card that takes the pill over, or null. */
  takeover?: PendingConfirmation | null
  onDecide?: SolChat['decide']
}

/** The pill: the usual stack, or a pending command card holding all of it. */
function PillSurface(p: SurfaceParts): React.JSX.Element {
  const stackRef = useRef<HTMLDivElement>(null)
  const active = p.takeover != null
  useTakeoverFocusReturn(active, stackRef)
  const panelOpen = p.hasThread || Boolean(p.regionCard)
  return (
    <div
      ref={stackRef}
      className="sol-pill-stack"
      data-takeover={active ? 'on' : 'off'}
      onKeyDownCapture={p.shortcut.onKeyDownCapture}
    >
      <div className="sol-pill-normal" inert={active} aria-hidden={active || undefined}>
        <div className="sol-pill-normal-inner">
          {panelOpen && (
            <PillPanel>
              {p.hasThread && p.thread}
              {p.regionCard}
            </PillPanel>
          )}
          {p.strip}
          {p.composer}
        </div>
      </div>
      {p.onDecide && <PillTakeover pending={p.takeover ?? null} onDecide={p.onDecide} />}
    </div>
  )
}

/** SOLUSDEV-319: the pill stacks a panel (opened only when it has content)
 *  over the bar; the panel and page layouts are one column. */
function Surface(p: SurfaceParts): React.JSX.Element {
  if (p.layout === 'pill') return <PillSurface {...p} />
  return (
    <div
      onKeyDownCapture={p.shortcut.onKeyDownCapture}
      style={{
        flex: 1,
        minHeight: 0,
        display: 'flex',
        flexDirection: 'column',
        width: '100%'
      }}
    >
      {p.thread}
      {p.regionCard}
      {p.strip}
      {p.composer}
    </div>
  )
}

/** SOLUSDEV-326: a decision resumes, and an answer goes, as every send does (SOL_SEND_MODE). */
function useCardRules(
  chat: SolChat,
  decideInMode: SolChat['decide'],
  onShowMe: (() => void) | undefined,
  cardsInSlot: boolean | undefined
): CardRules {
  const { answer } = chat
  const answerInMode = useCallback<SolChat['answer']>(
    (questionId, choice, text) => answer(questionId, choice, text, undefined, SOL_SEND_MODE),
    [answer]
  )
  return useMemo(
    () => ({ onDecide: decideInMode, onAnswer: answerInMode, onShowMe, cardsInSlot }),
    [decideInMode, answerInMode, onShowMe, cardsInSlot]
  )
}

/** The page and the sidebar send the workspace focus and pins; the window and the pill (their own
 *  renderer) send neither — null. */
function anchorIdsFor(
  layout: NonNullable<SolChatProps['layout']>,
  pinnedMentionIds: readonly string[] | undefined
): readonly string[] | null {
  return layout === 'page' || layout === 'sidebar' ? (pinnedMentionIds ?? []) : null
}

/** SOLUSDEV-341: `/report` and its pop-up. The pill is too small for one, so it offers neither. */
function useReportDialog(
  layout: NonNullable<SolChatProps['layout']>,
  projectId: string | null
): { onReport: (() => void) | undefined; dialog: React.ReactNode } {
  const [open, setOpen] = useState(false)
  return {
    onReport: layout === 'pill' ? undefined : () => setOpen(true),
    dialog: open && projectId && (
      <ReportDialog projectId={projectId} onClose={() => setOpen(false)} />
    )
  }
}

export function SolChat({
  projectId,
  layout = 'panel',
  chat: shared,
  pillFooterStart,
  pillFooterEnd,
  pinnedMentionIds,
  onUpload,
  onAddNodeFromGraph,
  onFocusEntity,
  onJumpFinding,
  cardsInSlot,
  processStrip = !cardsInSlot,
  emptyState,
  placeholder
}: SolChatProps): React.JSX.Element {
  // Hooks run unconditionally; with a shared instance the internal hook is
  // parked on a null project, which is inert (no fetch, no store writes).
  const ownChat = useSolChat(shared ? null : projectId)
  const chat = shared ?? ownChat
  // SOLUSDEV-317: an approved command resumes SOL (in Build — SOL_SEND_MODE);
  // Cmd/Ctrl+Enter approves the newest command card inside THIS surface only.
  const decideInMode = useCallback<SolChat['decide']>(
    (confirmationId, decision) => chat.decide(confirmationId, decision, SOL_SEND_MODE),
    [chat]
  )
  const shortcut = useCommandShortcut(chat.items)
  const report = useReportDialog(layout, projectId)
  const { region, clearRegion, sendWithRegion } = useRegionSend(
    chat,
    anchorIdsFor(layout, pinnedMentionIds)
  )
  const showMeHow = useShowMeHow(chat)
  const onShowMe = layout === 'pill' ? showMeHow : undefined
  const rules = useCardRules(chat, decideInMode, onShowMe, cardsInSlot)
  if (!projectId) {
    return (
      <div style={{ ...MUTED, padding: 16, textAlign: 'center' }}>
        Open a project to chat with SOL — it answers with evidence from that project&apos;s graph.
      </div>
    )
  }
  return (
    <CommandApprovalContext.Provider value={shortcut.registry}>
      <Surface
        layout={layout}
        shortcut={shortcut}
        hasThread={chat.items.length > 0}
        thread={
          <MessageList
            chat={chat}
            projectId={projectId}
            page={layout === 'page'}
            rules={rules}
            onFocusEntity={onFocusEntity}
            onJumpFinding={onJumpFinding}
            emptyState={emptyState}
          />
        }
        regionCard={
          region && (
            <RegionCard region={region} onAsk={() => sendWithRegion(ASK_WHAT_IS_THIS, [])} />
          )
        }
        strip={
          processStrip && (
            <ProcessStrip
              projectId={projectId}
              refreshSignal={chat.items.length}
              actionMode={SOL_SEND_MODE}
            />
          )
        }
        takeover={layout === 'pill' ? newestPendingCommand(chat.items) : null}
        onDecide={decideInMode}
        composer={
          <Composer
            streaming={chat.streaming}
            page={layout === 'page'}
            projectId={projectId}
            regionAttached={region !== null}
            onDismissRegion={clearRegion}
            onSend={sendWithRegion}
            onReport={report.onReport}
            pill={layout === 'pill'}
            footerStart={pillFooterStart}
            footerEnd={pillFooterEnd}
            onUpload={onUpload}
            onAddNodeFromGraph={onAddNodeFromGraph}
            placeholder={placeholder}
          />
        }
      />
      {report.dialog}
    </CommandApprovalContext.Provider>
  )
}
