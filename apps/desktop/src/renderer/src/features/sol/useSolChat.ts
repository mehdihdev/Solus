// SOLX-02 / SOLUSDEV-233: the chat surface's view of a project's SOL session.
// State and the streaming turn live in solChatStore — a session OUTLIVES this
// hook, so navigating away keeps the reply running and returning re-attaches.
// This hook only selects the session and keeps it synced to the project's
// active conversation.
import { useCallback, useEffect, useMemo } from 'react'
import type { SolActionMode, SolScreenshot } from './solApi'
import type { SolusSection } from '../../lib/api/resources'
import type { ContextUsedInfo } from './solStream'
import { selectConversationId, useSolSessionStore } from './solSessionStore'
import { workingLine } from './solChatItems'
import { useAuthStore } from '../../store/authStore'
import type { BenchNoticeEvent } from '@solus/shared-types'
import {
  answerQuestion,
  resumeCard as resumeCardInStore,
  sendBenchNotice as sendBenchNoticeInStore,
  sendNotice as sendNoticeInStore,
  surfaceField,
  surfaceSettings,
  type DecidedCard,
  type SolSurface,
  type TurnSettings
} from './solCardTurns'
import {
  afterLiveTurn,
  cardDecided as cardDecidedInStore,
  decideConfirmation,
  fileArtifact as fileArtifactInStore,
  selectConversation as selectConversationInStore,
  selectSession,
  sendMessage,
  startNewChat as startNewChatInStore,
  syncSession,
  useSolChatStore,
  type ChatArtifact,
  type ChatItem,
  type ChatStatus,
  type SendOptions as StoreSendOptions,
  type TraceEntry
} from './solChatStore'

export type { ChatArtifact, ChatItem, ChatStatus, SolSurface, TraceEntry }

/** What a send may carry beside its text. `conversationId` (SOLUSDEV-326) posts it to that
 *  conversation — the one a card was asked in — opening it first. */
export interface SendOptions extends StoreSendOptions {
  conversationId?: string
}

export interface SolChat {
  items: readonly ChatItem[]
  status: ChatStatus
  streaming: boolean
  /** SOLUSDEV-233: the latest turn's context manifest (labels only). */
  contextUsed: ContextUsedInfo | null
  /** True after a 402 turn rejection — drives the top-up card. */
  creditsExhausted: boolean
  activeConversationId: string | null
  /** `mentions` are graph entity ids the user picked with `@` — carried beside
   *  the text, never encoded into it. `screenshot` is the circled region for
   *  THIS turn only (SOLUSDEV-252 S3). `options` carries the Confirm-every-change
   *  choice and — from the SOL page only — the focus and pins (SOLUSDEV-321 P0-T3).
   *  Resolves true when the turn settled without error (failures are painted into
   *  the transcript, never thrown). */
  send: (
    content: string,
    actionMode: SolActionMode,
    mentions?: readonly string[],
    thinkHarder?: boolean,
    screenshot?: SolScreenshot,
    options?: SendOptions
  ) => Promise<boolean>
  /** Switch to another owned conversation (cancels any live turn first). */
  selectConversation: (conversationId: string) => void
  /** Forget the active conversation so the next send starts a fresh chat. */
  startNewChat: () => void
  /** CTR-03: record approve/reject for a parked action. Rejection is a decision
   *  too, so both clear the card; the arguments that execute are the stored
   *  server-side ones the user was shown, never re-sent from here. */
  decide: (
    confirmationId: string,
    decision: 'approve' | 'reject',
    /** SOLUSDEV-317: given, an approved command resumes SOL in this mode. */
    actionMode?: SolActionMode
  ) => Promise<void>
  /** SOLUSDEV-252 S5: file a turn's artifact into a `.solus` section (once). */
  fileArtifact: (artifactId: string, section: SolusSection) => Promise<void>
  /** SOLUSDEV-326: what SOL is doing now, in the running tool's own words; null when it has
   *  something to say or nothing runs. */
  working: string | null
  /** A device was plugged in (`MessageCreate.notice`): the server writes the turn. */
  sendNotice: (deviceRef: string) => Promise<boolean>
  /** Something happened on the Live Bench (`MessageCreate.notice` of kind `bench`): `ref` is the
   *  id of the part, robot, finding or run it is about. Resolves true when SOL was told; a notice
   *  the server declines leaves nothing in the thread. `stillWanted` is asked when its turn comes
   *  (it may wait behind a live one); false drops it unsent. */
  sendBenchNotice: (
    event: BenchNoticeEvent,
    ref: string,
    stillWanted?: () => boolean
  ) => Promise<boolean>
  /** Answer an open question card (`MessageCreate.answer`): 0 is its primary button. Never the
   *  decide route. `conversationId` is where the question was asked, when not the open chat. */
  answer: (
    questionId: string,
    choice: 0 | 1,
    text?: string,
    conversationId?: string,
    /** The mode the answering surface is in; a forcing surface overrides it. Omitted, Guide. */
    actionMode?: SolActionMode,
    /** Called once the answer turn was let through (it may have waited behind a live one). */
    onAdmitted?: () => void
  ) => Promise<boolean>
  /** A card was decided outside the thread (the page's slot): its row leaves the thread too.
   *  `null` is a refusal — the card is over with nothing approved or rejected. */
  cardDecided: (confirmationId: string, decision: 'approve' | 'reject' | null) => void
  /** SOL continues after a card decided outside the thread, in the card's own conversation. */
  resumeCard: (card: DecidedCard) => Promise<void>
}

/** What a typed send hands the store: its anchors, the surface's confirmation choice and, from
 *  the bench, the surface itself. The store passes everything but `forceConfirmation` on to the
 *  turn as it is (`sendMessage`). */
function storeOptions(
  turn: TurnSettings,
  anchors: StoreSendOptions
): StoreSendOptions & Pick<TurnSettings, 'surface'> {
  return {
    ...anchors,
    ...(turn.forceConfirmation === undefined ? {} : { forceConfirmation: turn.forceConfirmation }),
    ...surfaceField(turn)
  }
}

/** A bench notice is the event and an id, nothing else; it goes as the surface's turns do. */
function benchNotice(
  projectId: string | null,
  event: BenchNoticeEvent,
  ref: string,
  surface: SolSurface | undefined,
  stillWanted?: () => boolean
): Promise<boolean> {
  if (!projectId) return Promise.resolve(false)
  return sendBenchNoticeInStore(
    projectId,
    { kind: 'bench', event, ref },
    surfaceSettings(surface, 'do'),
    stillWanted
  )
}

/** `surface` (SOLUSDEV-326): on 'hardware' every turn this chat starts — typed, notice, answer,
 *  resume — goes as Build with confirmation, whatever mode the caller passes (`surfaceSettings`).
 *  On 'bench' (SOLUSDEV-330) the same, and its typed turns and answers say they came from the
 *  bench; only the Hardware surface queues a typed send behind a live turn. */
export function useSolChat(projectId: string | null, surface?: SolSurface): SolChat {
  const session = useSolChatStore((s) => selectSession(s, projectId))
  const conversationId = useSolSessionStore((s) => selectConversationId(s, projectId))

  // Keep the session pointed at the active conversation. syncSession no-ops
  // when they already match (including the id a live send just created), and
  // deliberately does NOT abort anything on unmount — sessions outlive pages.
  // A new sign-in or session (a new token) retries a history load the old token was refused.
  const token = useAuthStore((s) => (s.status === 'authenticated' ? s.accessToken : null))
  useEffect(() => {
    if (projectId) void syncSession(projectId)
  }, [projectId, conversationId, token])

  // S2-A: callbacks keyed on the project only, so memoised rows downstream
  // (onDecide) do not re-render on every store tick of a streaming turn.
  const send = useCallback<SolChat['send']>(
    async (content, actionMode, mentions, thinkHarder, screenshot, options) => {
      if (!projectId) return false
      const { conversationId: target, forceConfirmation, ...anchors } = options ?? {}
      const turn = surfaceSettings(surface, actionMode, forceConfirmation)
      const carried = storeOptions(turn, anchors)
      const start = (): Promise<boolean> =>
        sendMessage(projectId, content, turn.actionMode, mentions, thinkHarder, screenshot, carried)
      // Into a card's own conversation: wait for the live turn, then open it — never cut it off.
      // The Hardware surface waits too: its slot stays pressable while SOL replies, and a refused
      // press would vanish without a word.
      return target || surface === 'hardware'
        ? afterLiveTurn(projectId, target, start, false)
        : start()
    },
    [projectId, surface]
  )
  const selectConversation = useCallback<SolChat['selectConversation']>(
    (id) => {
      if (projectId) selectConversationInStore(projectId, id)
    },
    [projectId]
  )
  const startNewChat = useCallback<SolChat['startNewChat']>(() => {
    if (projectId) startNewChatInStore(projectId)
  }, [projectId])
  const decide = useCallback<SolChat['decide']>(
    (confirmationId, decision, actionMode) =>
      projectId
        ? decideConfirmation(
            projectId,
            confirmationId,
            decision,
            surface || actionMode ? surfaceSettings(surface, actionMode ?? 'guide') : undefined
          )
        : Promise.resolve(),
    [projectId, surface]
  )
  // SOLUSDEV-326: the card turns. Off a forcing surface an answer goes in the mode its caller is
  // in (Guide when it names none — a model-written question never switches the turn to Build) and
  // every one of them carries the session's own "Confirm every change" (`force` in solCardTurns).
  // A notice and a card resume go as Build, where a card can park; the server forces confirmation
  // on both, whatever is sent.
  const sendNotice = useCallback<SolChat['sendNotice']>(
    (deviceRef) =>
      projectId
        ? sendNoticeInStore(projectId, deviceRef, surfaceSettings(surface, 'do'))
        : Promise.resolve(false),
    [projectId, surface]
  )
  const sendBenchNotice = useCallback<SolChat['sendBenchNotice']>(
    (event, ref, stillWanted) => benchNotice(projectId, event, ref, surface, stillWanted),
    [projectId, surface]
  )
  const answer = useCallback<SolChat['answer']>(
    (questionId, choice, text, target, actionMode, onAdmitted) =>
      projectId
        ? answerQuestion(
            projectId,
            { questionId, choice, text, conversationId: target },
            surfaceSettings(surface, actionMode ?? 'guide'),
            onAdmitted
          )
        : Promise.resolve(false),
    [projectId, surface]
  )
  const cardDecided = useCallback<SolChat['cardDecided']>(
    (confirmationId, decision) => {
      if (projectId) cardDecidedInStore(projectId, confirmationId, decision)
    },
    [projectId]
  )
  const resumeCard = useCallback<SolChat['resumeCard']>(
    (card) =>
      projectId
        ? resumeCardInStore(projectId, card, surfaceSettings(surface, 'do'))
        : Promise.resolve(),
    [projectId, surface]
  )

  const fileArtifact = useCallback<SolChat['fileArtifact']>(
    (artifactId, section) =>
      projectId ? fileArtifactInStore(projectId, artifactId, section) : Promise.resolve(),
    [projectId]
  )

  return useMemo<SolChat>(
    () => ({
      items: session.items,
      status: session.status,
      streaming: session.streaming,
      contextUsed: session.contextUsed,
      creditsExhausted: session.creditsExhausted,
      activeConversationId: conversationId,
      send,
      selectConversation,
      startNewChat,
      decide,
      fileArtifact,
      working: workingLine(session.items),
      sendNotice,
      sendBenchNotice,
      answer,
      cardDecided,
      resumeCard
    }),
    [
      session,
      conversationId,
      send,
      selectConversation,
      startNewChat,
      decide,
      fileArtifact,
      sendNotice,
      sendBenchNotice,
      answer,
      cardDecided,
      resumeCard
    ]
  )
}
