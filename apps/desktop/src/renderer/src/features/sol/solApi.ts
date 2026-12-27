// SOLX-02: typed wrappers over the SOL chat endpoints (SOLUSDEV-135 backend,
// API-implementation.md §11) — project-scoped, owner-private conversations.
// JSON endpoints ride the shared typed client; the streaming turn is the one
// endpoint the envelope client cannot carry (SSE arrives on a POST), so it
// uses fetch + ReadableStream here — in this module, never raw fetch in
// components — and feeds the pure solStream parser.
import type {
  EngineeringPreferences,
  QuestionAnswer,
  SceneRef,
  SolNotice
} from '@solus/shared-types'
import { api, joinUrl, type ApiClient } from '../../lib/api/client'
import { resolveApiBaseUrl } from '../../lib/cspConnect'
import { ApiError } from '../../lib/api/envelope.types'
import { unwrapEnvelope } from '../../lib/api/client'
import { createSolStreamParser, type SolStreamEvent } from './solStream'
import { toPendingConfirmation, type PendingConfirmation } from '../../lib/api/solStream'
import type { SolFrontApp } from '../../../../main/drive/frontAppShape'
import { toFrontAppBody } from './frontAppBody'

/** How SOL may act on one message: explain and point, or operate tools (SOLX-01). */
export type SolActionMode = 'guide' | 'do'

/** The one screen capture a turn may carry (SOLUSDEV-252 S3, sol-window.md §8):
 *  the crop the user circled plus the downscaled surrounding screen, both
 *  base64 PNG — or (SOLUSDEV-324) the whole-screen JPEG taken at summon, with
 *  no context — held in memory for exactly one send. Never cached, never logged. */
export interface SolScreenshot {
  media_type: 'image/png' | 'image/jpeg'
  data: string
  width: number
  height: number
  source: { app: string; title: string } | null
  context: string | null
}

export interface SolConversation {
  id: string
  project_id: string
  title: string | null
  created_by: string
  created_at: string
  updated_at: string
}

/** One persisted turn as served by GET …/turns (newest first). */
export interface SolTurn {
  id: string
  conversation_id: string
  role: 'user' | 'assistant' | 'tool'
  content: string
  attrs: Record<string, unknown>
  created_at: string
}

export function createSolConversation(
  projectId: string,
  title?: string,
  client: ApiClient = api
): Promise<SolConversation> {
  return client.request<SolConversation>(
    `/projects/${encodeURIComponent(projectId)}/sol/conversations`,
    {
      method: 'POST',
      body: title === undefined ? {} : { title }
    }
  )
}

/** SOLUSDEV-330: ask the caller's own companion to export `entityId`'s board as a 3D model
 *  (docs/api/kicad-development.md, "Board 3D model"); the reply names the stored artifact. A
 *  refusal is the envelope error, whose message says why. */
export async function requestBoardModel(
  projectId: string,
  entityId: string,
  client: ApiClient = api
): Promise<{ artifactId: string }> {
  const ref = await client.request<{ artifact_id: string }>(
    `/projects/${encodeURIComponent(projectId)}/entities/${encodeURIComponent(entityId)}/board-model`,
    { method: 'POST', body: {} }
  )
  return { artifactId: ref.artifact_id }
}

/** The caller's conversations for the project, newest first (SOLUSDEV-233). */
export function listSolConversations(
  projectId: string,
  client: ApiClient = api
): Promise<SolConversation[]> {
  return client.request<SolConversation[]>(
    `/projects/${encodeURIComponent(projectId)}/sol/conversations`
  )
}

/** Rename an owned conversation (SOLUSDEV-233 sidebar context menu). */
export function renameSolConversation(
  projectId: string,
  conversationId: string,
  title: string,
  client: ApiClient = api
): Promise<SolConversation> {
  return client.request<SolConversation>(
    `/projects/${encodeURIComponent(projectId)}/sol/conversations/${encodeURIComponent(conversationId)}`,
    { method: 'PATCH', body: { title } }
  )
}

/** Soft-delete an owned conversation (SOLUSDEV-233). */
export function deleteSolConversation(
  projectId: string,
  conversationId: string,
  client: ApiClient = api
): Promise<void> {
  return client.request<void>(
    `/projects/${encodeURIComponent(projectId)}/sol/conversations/${encodeURIComponent(conversationId)}`,
    { method: 'DELETE' }
  )
}

/** Latest page of turns, newest first (the UI reverses for display). */
export function listSolTurns(
  projectId: string,
  conversationId: string,
  client: ApiClient = api
): Promise<SolTurn[]> {
  return client.request<SolTurn[]>(
    `/projects/${encodeURIComponent(projectId)}/sol/conversations/${encodeURIComponent(conversationId)}/turns`
  )
}

/** Server-owned active cards; cached text is never approval authority. */
export async function listSolConfirmations(
  projectId: string,
  conversationId: string,
  client: ApiClient = api
): Promise<PendingConfirmation[]> {
  const rows = await client.request<Record<string, unknown>[]>(
    `/projects/${encodeURIComponent(projectId)}/sol/conversations/${encodeURIComponent(conversationId)}/confirmations`
  )
  return rows.flatMap((data) => {
    const card = toPendingConfirmation({ type: 'tool_confirmation', data })
    return card ? [card] : []
  })
}

// Same resolution as lib/api/client.ts, through the shared helper so the two can
// never disagree. This used `??`, which only catches null/undefined — a blank
// `VITE_API_BASE_URL=` therefore survived as '', and `joinUrl('', …)` yields a
// RELATIVE url resolved against the renderer's own origin, so every SOL turn and
// stream missed the API. Hermeticity no longer rides on blank: vitest pins an
// unroutable `.invalid` host instead (see vitest.config.ts).
export const DEFAULT_BASE_URL = resolveApiBaseUrl(import.meta.env.VITE_API_BASE_URL)

export async function defaultToken(): Promise<string | null> {
  // Lazy import to avoid a module-load cycle with the store (client.ts idiom).
  const { useAuthStore } = await import('../../store/authStore')
  return useAuthStore.getState().accessToken
}

/** The pill's front-app snapshot. Only the SOL window subscribes to main's
 *  pushes (useFrontAppSnapshot), so in every other renderer this is null. */
async function defaultFrontApp(): Promise<SolFrontApp | null> {
  const { useSolWindowStore } = await import('./solWindowStore')
  return useSolWindowStore.getState().frontApp
}

export interface StreamSolMessageInput {
  projectId: string
  conversationId: string
  content: string
  actionMode: SolActionMode
  /** S1-W3: the composer's "Think harder" — one routing tier up for this turn.
   *  Sent only when on, so the default body shape is unchanged. */
  thinkHarder?: boolean
  /** Enforce central confirmation even for routine Build writes. */
  forceConfirmation?: boolean
  /**
   * SOLUSDEV-317 (code-command-execution.md §5.5): continue the turn after an
   * approved command card. With it, `content` may be empty and is then omitted
   * from the body — the server stores no user turn.
   */
  resumeConfirmationId?: string
  /**
   * SOLUSDEV-317 §11.2: wake SOL because an interactive process it started is
   * waiting for input. Exclusive with content, screenshot and resume — the body
   * carries only this and the turn settings.
   */
  processPrompt?: { readonly processId: string; readonly promptSeq: number }
  /**
   * SOLUSDEV-326 (action-gate contract §Cards 4, 5): a turn whose words Solus writes — a device
   * that was plugged in, something that happened on the Live Bench (SOLUSDEV-330), or the answer
   * to an open question card. Exclusive with content, screenshot, resume and wake: the body
   * carries only it and the turn settings.
   */
  notice?: SolNotice
  answer?: QuestionAnswer
  /** SOLUSDEV-330 P9: a picked scene node's id alone (no content key; the body says surface 'bench'). */
  scene?: SceneRef
  /**
   * SOLUSDEV-330 (API-implementation.md §11): the turn came from the Live Bench's SOL. It grants
   * nothing; the server gives such a turn the bench block. Sent on typed turns, answers and
   * resumes; never on a notice (its kind already says it) and never on a wake.
   */
  surface?: 'bench'
  /**
   * Graph entity ids the user pointed at with `@`. Sent alongside the text
   * rather than encoded in it, so the composer's `trim()` and any later edit to
   * the prose cannot invalidate an offset.
   */
  mentions?: readonly string[]
  /**
   * SOLUSDEV-321 P0-T3: where the person is looking — the workspace focus and the trail they
   * came through (oldest first, the focus itself excluded). Sent by the SOL page only, and
   * only when there is a focus; the server drops a stale id in it instead of refusing the turn.
   */
  focus?: { readonly entityId: string; readonly path: readonly string[] }
  /** The chat's pinned nodes, kept apart from the typed `@` mentions. Omitted when empty. */
  pins?: readonly string[]
  /** The finding this turn was asked from (the server 404s one the project cannot see). */
  findingId?: string
  /** The bench robot this turn was asked from (same). */
  robotId?: string
  /**
   * SOLUSDEV-244: the user's engineering conventions from their own
   * `~/.solus/preferences.json`. Sent with the turn (the server keeps no copy)
   * and fenced into the system prompt above the shipped references. Omitted
   * when there is nothing written, so the body shape stays minimal.
   */
  preferences?: EngineeringPreferences | null
  /** The attached screen region, when the user circled one for this turn. */
  screenshot?: SolScreenshot
  /**
   * SOLUSDEV-319 slice 4: the app the pill was summoned over (sol-drive.md §2.2).
   * Omitted ⇒ the pill's snapshot (null outside the SOL window). Sent as
   * `front_app` on `do` turns only — never on a resume or a wake turn. The real gate is the
   * drive consent: main's snapshot is null unless "SOL can use your mouse and keyboard" is on.
   */
  frontApp?: SolFrontApp | null
  /** Receives each validated stream event in arrival order. */
  onEvent: (event: SolStreamEvent) => void
  signal?: AbortSignal
  fetchImpl?: typeof fetch
  getToken?: () => Promise<string | null>
  baseUrl?: string
}

/** SOLUSDEV-321 P0-T3: the anchors a turn carries beside its text, each sent only when it has
 *  something to say — so the default body stays the minimal one. */
function anchorFields(input: StreamSolMessageInput): Record<string, unknown> {
  return {
    ...(input.focus ? { focus: { entity_id: input.focus.entityId, path: input.focus.path } } : {}),
    ...(input.pins?.length ? { pins: input.pins } : {}),
    ...(input.findingId ? { finding_id: input.findingId } : {}),
    ...(input.robotId ? { robot_id: input.robotId } : {})
  }
}

/** A resume turn repeats its confirmation id and omits empty text; any other
 *  turn sends its text. */
function textFields(
  input: StreamSolMessageInput,
  resume: StreamSolMessageInput['resumeConfirmationId']
): Record<string, unknown> {
  return {
    ...(resume && input.content === '' ? {} : { content: input.content }),
    ...(resume ? { resume_confirmation_id: resume } : {})
  }
}

/** The per-turn options of a typed turn or a resume, each sent only when set. */
function optionFields(input: StreamSolMessageInput): Record<string, unknown> {
  return {
    ...(input.forceConfirmation === true ? { force_confirmation: true } : {}),
    ...(input.thinkHarder ? { think_harder: true } : {}),
    ...(input.preferences ? { preferences: input.preferences } : {}),
    ...(input.screenshot ? { screenshot: input.screenshot } : {}),
    ...(input.surface ? { surface: input.surface } : {})
  }
}

/** An answer's body: the answer, the turn settings, and the screen it was given on. */
function answerBody(input: StreamSolMessageInput, answer: QuestionAnswer): Record<string, unknown> {
  return {
    answer,
    ...settingFields(input),
    ...(input.surface ? { surface: input.surface } : {})
  }
}

/** The JSON body of a turn. `mentions` is always present, so the server sees
 *  one body shape whether or not the user picked anything. A resume turn omits
 *  `content` when it is empty. */
function turnBody(
  input: StreamSolMessageInput,
  frontApp: SolFrontApp | null
): Record<string, unknown> {
  if (input.processPrompt) return wakeBody(input, input.processPrompt)
  if (input.notice) return { notice: input.notice, ...settingFields(input) }
  if (input.answer) return answerBody(input, input.answer)
  if (input.scene) return { scene: input.scene, surface: 'bench', ...settingFields(input) }
  const resume = input.resumeConfirmationId
  const sendFront = !resume && input.actionMode === 'do' && frontApp !== null
  return {
    ...textFields(input, resume),
    action_mode: input.actionMode,
    mentions: input.mentions ?? [],
    ...anchorFields(input),
    ...optionFields(input),
    ...(sendFront ? { front_app: toFrontAppBody(frontApp) } : {})
  }
}

/** The settings of a turn whose words Solus writes (a wake, a notice, an answer). Never the
 *  surface: a wake and a notice spread this as their whole settings. */
function settingFields(input: StreamSolMessageInput): Record<string, unknown> {
  return {
    action_mode: input.actionMode,
    ...(input.forceConfirmation === true ? { force_confirmation: true } : {}),
    ...(input.preferences ? { preferences: input.preferences } : {})
  }
}

/** A wake turn's body (§11.2): the prompt reference plus the turn settings. */
function wakeBody(
  input: StreamSolMessageInput,
  prompt: NonNullable<StreamSolMessageInput['processPrompt']>
): Record<string, unknown> {
  return {
    process_prompt: { process_id: prompt.processId, prompt_seq: prompt.promptSeq },
    ...settingFields(input)
  }
}

/** The request the turn POSTs. */
async function turnRequest(input: StreamSolMessageInput): Promise<RequestInit> {
  const token = await (input.getToken ?? defaultToken)()
  const headers: Record<string, string> = {
    'Content-Type': 'application/json',
    Accept: 'text/event-stream'
  }
  if (token) headers.Authorization = `Bearer ${token}`
  const frontApp = input.frontApp !== undefined ? input.frontApp : await defaultFrontApp()
  const body = JSON.stringify(turnBody(input, frontApp))
  return { method: 'POST', headers, body, signal: input.signal }
}

/**
 * POST one user message and stream SOL's reply. Resolves when the stream ends;
 * rejects on a non-2xx status or transport failure. Malformed frames are
 * dropped by the parser, never delivered.
 */
export async function streamSolMessage(input: StreamSolMessageInput): Promise<void> {
  const fetchImpl = input.fetchImpl ?? globalThis.fetch
  const path = `/projects/${encodeURIComponent(input.projectId)}/sol/conversations/${encodeURIComponent(input.conversationId)}/messages`
  const res = await fetchImpl(
    joinUrl(input.baseUrl ?? DEFAULT_BASE_URL, path),
    await turnRequest(input)
  )
  if (!res.ok || res.body === null) throw await streamFailure(res)

  const reader = res.body.getReader()
  const decoder = new TextDecoder()
  const parser = createSolStreamParser()
  for (;;) {
    const { done, value } = await reader.read()
    if (done) break
    for (const event of parser.push(decoder.decode(value, { stream: true }))) {
      input.onEvent(event)
    }
  }
}

/** A refused turn's error, keeping the envelope's code (`resume_limit`,
 *  `already_resumed`, …) when the body carries one. */
export async function streamFailure(res: Response): Promise<ApiError> {
  const fallback = new ApiError(
    res.status,
    'sol_stream_failed',
    `SOL stream failed (${res.status})`
  )
  if (res.ok) return fallback
  try {
    const body: unknown = JSON.parse(await res.text())
    const error = (body as { error?: { code?: unknown } } | null)?.error
    if (typeof error?.code !== 'string') return fallback
    unwrapEnvelope<never>(res.status, body)
  } catch (thrown) {
    if (thrown instanceof ApiError) return thrown
  }
  return fallback
}

export interface ArtifactTransport {
  maxBytes?: number
  signal?: AbortSignal
  fetchImpl?: typeof fetch
  getToken?: () => Promise<string | null>
  baseUrl?: string
}

/** GET …/artifacts/{id}/content as a Blob (SOLUSDEV-252 S5, artifacts.md §4).
 *  The route needs the bearer, so an `<img src=uri>` can never work — fetch
 *  here, hand back bytes for an object URL. A refusal is the envelope error. */
export async function fetchArtifactBlob(
  projectId: string,
  artifactId: string,
  transport: ArtifactTransport = {}
): Promise<Blob> {
  const token = await (transport.getToken ?? defaultToken)()
  const headers: Record<string, string> = {}
  if (token) headers.Authorization = `Bearer ${token}`
  const path = `/projects/${encodeURIComponent(projectId)}/artifacts/${encodeURIComponent(artifactId)}/content`
  const res = await (transport.fetchImpl ?? globalThis.fetch)(
    joinUrl(transport.baseUrl ?? DEFAULT_BASE_URL, path),
    { headers, signal: transport.signal }
  )
  if (res.ok) {
    return boundedArtifactBlob(res, transport.maxBytes)
  }
  let body: unknown = null
  try {
    body = JSON.parse(await res.text())
  } catch {
    body = null
  }
  return unwrapEnvelope<Blob>(res.status, body)
}

async function boundedArtifactBlob(res: Response, limit?: number): Promise<Blob> {
  if (limit === undefined) return res.blob()
  await validateArtifactBound(res, limit)
  if (!res.body) throw new Error('Artifact content is unavailable')
  const reader = res.body.getReader()
  const chunks: Uint8Array<ArrayBuffer>[] = []
  let total = 0
  try {
    for (;;) {
      const { done, value } = await reader.read()
      if (done) break
      total += value.byteLength
      if (total > limit) throw new Error('Artifact exceeds bound')
      chunks.push(new Uint8Array(value))
    }
    return new Blob(chunks, { type: res.headers.get('content-type')?.split(';')[0] ?? '' })
  } finally {
    await reader.cancel()
    reader.releaseLock()
  }
}

async function validateArtifactBound(res: Response, limit: number): Promise<void> {
  if (!Number.isSafeInteger(limit) || limit < 1) throw new Error('Invalid artifact bound')
  if (Number(res.headers.get('content-length')) > limit) {
    await res.body?.cancel()
    throw new Error('Artifact exceeds bound')
  }
}
