// SOLUSDEV-326 P3: the turns a card surface starts beside a typed message
// (docs/contracts/action-gate.md §Cards 4, 5, 7): a device notice, the answer to a question card,
// and the resume after a decided card. Each is the store's ordinary streamed turn (`runTurn`) —
// one live turn per project, the same admission — never a second send path. A card belongs to the
// conversation it was asked in, so an answer or a resume first opens that conversation. Each waits
// its turn behind a live one (the store's `afterLiveTurn`): nothing is dropped, nothing live is
// cut off.
import type { BenchNotice, BenchNoticeEvent, OpenCard, SceneRef } from '@solus/shared-types'
import { QUESTION_TOOL } from '../../lib/api/card'
import type { SolActionMode } from './solApi'
import { writeCachedChat } from './solCache'
import { blankItem } from './solChatItems'
import {
  admitTurn,
  afterLiveTurn,
  patchSession,
  resumeTurn,
  runTurn,
  selectSession,
  sendMessage,
  useSolChatStore,
  type ChatItem
} from './solChatStore'

/** A surface whose every turn is Build with confirmation, whatever the shared toggle says. */
export type SolSurface = 'hardware' | 'bench'

export interface TurnSettings {
  actionMode: SolActionMode
  forceConfirmation?: boolean
  /** SOLUSDEV-330: the turn came from the Live Bench's SOL (`MessageCreate.surface`). It grants
   *  nothing; the server gives such a turn the bench block. */
  surface?: 'bench'
}

/** The ONE place a surface overrides the turn settings: on the Hardware surface and on the Live
 *  Bench every send, notice, answer and resume parks a card (Guide would refuse the call before
 *  it parks). The server forces the same for notices and card resumes; this covers the typed
 *  ones too. The bench also says where the turn came from. */
export function surfaceSettings(
  surface: SolSurface | undefined,
  actionMode: SolActionMode,
  forceConfirmation?: boolean
): TurnSettings {
  if (surface === 'bench') return { actionMode: 'do', forceConfirmation: true, surface: 'bench' }
  return surface === 'hardware'
    ? { actionMode: 'do', forceConfirmation: true }
    : { actionMode, ...(forceConfirmation === undefined ? {} : { forceConfirmation }) }
}

/** The bench's mark on a turn that carries one (typed, answer, resume); nothing anywhere else. */
export const surfaceField = (settings: TurnSettings): { surface?: 'bench' } =>
  settings.surface ? { surface: settings.surface } : {}

const NOTICE_PROMPT = 'a device you plugged in'
/** The server's word for a missing secondary button (routers/sol_cards.py `NOT_NOW`). */
const NOT_NOW = 'Not now'
let turnSeq = 0

const sessionOf = (projectId: string): ReturnType<typeof selectSession> =>
  selectSession(useSolChatStore.getState(), projectId)

/** The surface's choice when it makes one, else the session's own "Confirm every change". */
const force = (projectId: string, settings: TurnSettings): { forceConfirmation?: true } =>
  (settings.forceConfirmation ?? sessionOf(projectId).forceConfirmation) === true
    ? { forceConfirmation: true }
    : {}

/** What the thread says the moment a notice goes; the server's stored words replace it when
 *  history next loads. */
export const NOTICE_LINE = 'Solus told SOL about a device plugged into this computer.'

/** Drop a notice's line when no reply of SOL's follows it: the server declined the notice on
 *  purpose (debounced, device gone) and the store took its reply row away. */
function dropUnansweredNotice(projectId: string, lineId: string): void {
  patchSession(projectId, (session) => {
    const at = session.items.findIndex((item) => item.id === lineId)
    if (at < 0 || session.items[at + 1]?.role === 'assistant') return session
    return { ...session, items: session.items.filter((item) => item.id !== lineId) }
  })
}

/** "Something was plugged in": the server checks the device and writes the turn's words, so
 *  nothing of the person's is sent and no bubble is drawn: a quiet Solus line marks it, from
 *  the moment it is admitted. A debounced notice vanishes, line and all. */
export function sendNotice(
  projectId: string,
  deviceRef: string,
  settings: TurnSettings
): Promise<boolean> {
  const start = async (): Promise<boolean> => {
    if (!admitTurn(projectId)) return false
    const line: ChatItem = {
      ...blankItem(`local-notice-${++turnSeq}`, 'user', NOTICE_LINE),
      kind: 'notice'
    }
    const sent = await runTurn(projectId, NOTICE_PROMPT, line, {
      projectId,
      content: '',
      actionMode: settings.actionMode,
      notice: { kind: 'device', device_ref: deviceRef },
      ...force(projectId, settings)
    })
    dropUnansweredNotice(projectId, line.id)
    return sent
  }
  return afterLiveTurn(projectId, undefined, start, false)
}

/** What the thread says the moment a bench notice goes, one line per event (sol-sidebar.md "On
 *  Live Bench"); the server's stored words replace it when history next loads. */
export const BENCH_NOTICE_LINES: Readonly<Record<BenchNoticeEvent, string>> = {
  added: 'Solus told SOL what was added to the bench.',
  finding: 'Solus told SOL about a new finding on the bench.',
  stopped: 'Solus told SOL the recording stopped.',
  opened: 'Solus told SOL which session was opened.'
}

const BENCH_NOTICE_PROMPT = 'something on your Live Bench'
/** The answers the server declines a bench notice with on purpose: capped or told already
 *  (409), the thing is not on this person's bench (422), no bench on this API (503). */
const BENCH_NOTICE_DECLINED: ReadonlySet<number> = new Set([409, 422, 503])

/** The fetch a bench notice goes through, remembering the status it was answered with. The store
 *  reports a failed turn as a boolean and keeps quiet only about the device notice's refusals
 *  (`notice_debounced`, a 422); the bench's `notice_capped` and 503 it paints as a failure. */
function statusProbe(): {
  fetchImpl: typeof fetch
  status: () => number
  declined: () => boolean
} {
  let status = 0
  const fetchImpl: typeof fetch = async (input, init) => {
    const response = await globalThis.fetch(input, init)
    status = response.status
    return response
  }
  return { fetchImpl, status: () => status, declined: () => BENCH_NOTICE_DECLINED.has(status) }
}

/** Take a declined bench notice out of the thread: its line, and the reply row under it when
 *  that holds the refusal the store painted. */
function dropDeclinedBenchNotice(projectId: string, lineId: string): void {
  patchSession(projectId, (session) => {
    const at = session.items.findIndex((item) => item.id === lineId)
    if (at < 0) return session
    const reply = session.items[at + 1]
    const gone = reply?.role === 'assistant' && reply.error ? [lineId, reply.id] : [lineId]
    return { ...session, items: session.items.filter((item) => !gone.includes(item.id)) }
  })
}

/** "Something happened on the bench" (SOLUSDEV-330): the server checks the thing and writes the
 *  turn's words, so only the event and an id are sent, never a name or a number, and no bubble
 *  is drawn: a quiet Solus line marks it. A notice the server declines vanishes, line and all.
 *  Resolves true when SOL was told. Written out beside `sendNotice` on purpose: that one is the
 *  Hardware page's and stays as it is. `stillWanted` is asked when the turn comes, which may be
 *  after a live turn settled: a notice no longer wanted is dropped, no line and no request. */
export function sendBenchNotice(
  projectId: string,
  notice: BenchNotice,
  settings: TurnSettings,
  stillWanted?: () => boolean
): Promise<boolean> {
  const start = async (): Promise<boolean> => {
    if (stillWanted && !stillWanted()) return false
    if (!admitTurn(projectId)) return false
    const line: ChatItem = {
      ...blankItem(`local-notice-${++turnSeq}`, 'user', BENCH_NOTICE_LINES[notice.event]),
      kind: 'notice'
    }
    const probe = statusProbe()
    const sent = await runTurn(projectId, BENCH_NOTICE_PROMPT, line, {
      projectId,
      content: '',
      actionMode: settings.actionMode,
      notice: { kind: 'bench', event: notice.event, ref: notice.ref },
      fetchImpl: probe.fetchImpl,
      ...force(projectId, settings)
    })
    if (probe.declined()) dropDeclinedBenchNotice(projectId, line.id)
    return sent && !probe.declined()
  }
  return afterLiveTurn(projectId, undefined, start, false)
}

/** The thread's line the moment a scene pick goes (the server's stored words replace it later). */
export const BENCH_SCENE_LINE = 'Solus told SOL which scene you picked.'
/** The thread's words for a pick the server refused (422; `sol_bench_scene.SCENE_REFUSED`). */
export const BENCH_SCENE_REFUSED = 'That scene is not available.'
const BENCH_SCENE_PROMPT = 'a scene on your Live Bench'

/** A pick SOL was never told of (no 2xx: refused, capped, offline, never sent): its line goes and
 *  the cache the settled turn wrote is written again without it. The reply row keeps the store's
 *  own failure, except a 422, whose refusal is said in fixed words. */
function dropUntoldScenePick(projectId: string, lineId: string, refused: boolean): void {
  patchSession(projectId, (session) => {
    const at = session.items.findIndex((item) => item.id === lineId)
    if (at < 0) return session
    const reply = session.items[at + 1]
    const items = session.items.flatMap((item) => {
      if (item.id === lineId) return []
      return refused && item === reply && reply.role === 'assistant' && reply.error
        ? [{ ...reply, error: BENCH_SCENE_REFUSED }]
        : [item]
    })
    return { ...session, items }
  })
  const session = sessionOf(projectId)
  if (session.conversationId !== null)
    writeCachedChat(projectId, session.conversationId, session.items)
}

/** The Simulation panel's sends still waiting their turn, keyed by which send, project and
 *  payload. Module-wide on purpose: the panel that pressed goes when Live Bench opens, and its
 *  successor must see the wait. */
const waitingBenchSends = new Set<string>()

/** Wait behind a live turn, then `start`, unless the same send already waits or is still being
 *  answered: that press is a no-op (false). The key is held until `start` itself has ended (for
 *  a sent turn, until its whole streamed answer is over; else when it was refused, failed, or
 *  given up on a sign-out), so the same press then goes again. */
async function onceWhileWaiting(
  key: readonly [send: 'scene' | 'typed', projectId: string, payload: string],
  start: () => Promise<boolean>
): Promise<boolean> {
  const id = JSON.stringify(key)
  if (waitingBenchSends.has(id)) return false
  waitingBenchSends.add(id)
  try {
    return await afterLiveTurn(key[1], undefined, start, false)
  } finally {
    waitingBenchSends.delete(id)
  }
}

/** A scene picked in the Simulation panel (SOLUSDEV-330 P9): only the node's id is sent, never a
 *  name or a path; the server writes the turn's words. A quiet Solus line marks it, no bubble.
 *  Waits behind a live turn, as a notice does; the same pick pressed again meanwhile is a no-op. */
export function sendBenchScene(
  projectId: string,
  sceneId: SceneRef,
  settings: TurnSettings
): Promise<boolean> {
  const start = async (): Promise<boolean> => {
    if (!admitTurn(projectId)) return false
    const line: ChatItem = {
      ...blankItem(`local-scene-${++turnSeq}`, 'user', BENCH_SCENE_LINE),
      kind: 'notice'
    }
    const probe = statusProbe()
    const sent = await runTurn(projectId, BENCH_SCENE_PROMPT, line, {
      projectId,
      content: '',
      actionMode: settings.actionMode,
      scene: sceneId,
      fetchImpl: probe.fetchImpl,
      ...force(projectId, settings)
    })
    const status = probe.status()
    if (status < 200 || status >= 300) dropUntoldScenePick(projectId, line.id, status === 422)
    return sent
  }
  return onceWhileWaiting(['scene', projectId, sceneId], start)
}

/** A typed bench turn with Solus's fixed words (the Simulation panel's test Run and Run on Live
 *  Bench): the store's ordinary send, waiting behind a live turn as a scene pick does, so a
 *  press while SOL is replying is sent after it, never dropped with no word. The same words
 *  pressed again while the first still waits, or while SOL still answers it, are a no-op (false). */
export function sendBenchTyped(
  projectId: string,
  content: string,
  settings: TurnSettings
): Promise<boolean> {
  const options = {
    forceConfirmation: settings.forceConfirmation === true,
    ...surfaceField(settings)
  }
  const start = (): Promise<boolean> =>
    sendMessage(projectId, content, settings.actionMode, [], false, undefined, options)
  return onceWhileWaiting(['typed', projectId, content], start)
}

export interface CardAnswer {
  questionId: string
  /** 0 is the card's primary button, 1 its secondary. */
  choice: 0 | 1
  text?: string
  /** The conversation the question was asked in; omitted, the open one. */
  conversationId?: string
}

/** The answer as the server stores the turn (routers/sol_cards.py `answer_prompt`): the button's
 *  label is model-written, so it is quoted as data and never reads as the person's own words.
 *  An answer to a card that is no question is an edit of its field: `<label>: "<value>"`. Only
 *  the live receipt is drawn from this; the server writes the turn itself. */
function answerLabel(projectId: string, answer: CardAnswer): string {
  const row = sessionOf(projectId)
    .items.flatMap((item) => item.confirmations)
    .find((c) => c.confirmationId === answer.questionId)
  const card = row?.card
  if (!card) return 'Answered'
  const typed = answer.text?.trim()
  if (row.tool !== QUESTION_TOOL && card.field && typed)
    return `${card.field.label}: ${JSON.stringify(typed)}`
  const chose = `Chose ${JSON.stringify(answer.choice === 0 ? card.primary : (card.secondary ?? NOT_NOW))}`
  return typed ? `${chose} — ${typed}` : chose
}

/** Take the answered question out of the thread — and a restored "Awaiting your approval" row
 *  it was the last of. Returns how to put it back when the answer never reached SOL. */
function takeQuestion(projectId: string, questionId: string): () => void {
  const holds = (item: ChatItem): boolean =>
    item.confirmations.some((c) => c.confirmationId === questionId)
  const before = sessionOf(projectId).items
  const at = before.findIndex(holds)
  const question = before[at]?.confirmations.find((c) => c.confirmationId === questionId)
  if (!question) return () => undefined
  const holder = before[at]
  patchSession(projectId, (session) => ({
    ...session,
    items: session.items.flatMap((item) => {
      if (!holds(item)) return [item]
      const confirmations = item.confirmations.filter((c) => c.confirmationId !== questionId)
      return item.id.startsWith('approvals-') && confirmations.length === 0
        ? []
        : [{ ...item, confirmations }]
    })
  }))
  return () =>
    patchSession(projectId, (session) => {
      // A history load meanwhile may have brought it back already.
      if (session.items.some(holds)) return session
      const items = session.items.some((item) => item.id === holder.id)
        ? session.items.map((item) =>
            item.id === holder.id
              ? { ...item, confirmations: [...item.confirmations, question] }
              : item
          )
        : [
            ...session.items.slice(0, at),
            { ...holder, confirmations: [question] },
            ...session.items.slice(at)
          ]
      return { ...session, items }
    })
}

/** Answer an open question card with a turn — never the decide route, which knows no question.
 *  The server closes the question and writes the stored turn from the button and the text.
 *  Resolves false, with the question back in the thread, when the turn did not go through. */
export function answerQuestion(
  projectId: string,
  answer: CardAnswer,
  settings: TurnSettings,
  /** Called once the answer turn was let through, before it is sent. */
  onAdmitted?: () => void
): Promise<boolean> {
  const start = async (): Promise<boolean> => {
    if (!admitTurn(projectId)) return false
    onAdmitted?.()
    // Drawn as a receipt naming the button (UserRow), the same as the stored turn after a reload.
    const bubble: ChatItem = {
      ...blankItem(`local-answer-${++turnSeq}`, 'user', answerLabel(projectId, answer)),
      kind: 'answer'
    }
    // The question leaves the thread with the press, as a decided card does.
    const putBack = takeQuestion(projectId, answer.questionId)
    const sent = await runTurn(projectId, bubble.content, bubble, {
      projectId,
      content: '',
      actionMode: settings.actionMode,
      answer: {
        question_id: answer.questionId,
        choice: answer.choice,
        ...(answer.text ? { text: answer.text } : {})
      },
      ...force(projectId, settings),
      ...surfaceField(settings)
    })
    // ponytail: a turn that failed after the server took the answer also puts it back; the next
    // press is then refused by the server (the question is closed) and says so in the thread.
    if (!sent) putBack()
    return sent
  }
  return afterLiveTurn(projectId, answer.conversationId, start, false)
}

/** A decided card, as the page's slot knows it. With `card`, its server-sent flag is honoured. */
export type DecidedCard = Pick<OpenCard, 'confirmation_id' | 'conversation_id'> & {
  card?: Pick<OpenCard['card'], 'resumes'>
}

/** SOL continues after a card decided outside the thread (the page's slot), in the card's own
 *  conversation, through the store's one resume. The flag that admits it is the server's: the
 *  row's STORED `card.resumes`, which the server checks again; there is no tool list here. */
export async function resumeCard(
  projectId: string,
  card: DecidedCard,
  settings: TurnSettings
): Promise<void> {
  if (card.card && !card.card.resumes) return
  await resumeTurn(
    projectId,
    card.confirmation_id,
    settings.actionMode,
    settings.forceConfirmation,
    card.conversation_id,
    settings.surface
  )
}
