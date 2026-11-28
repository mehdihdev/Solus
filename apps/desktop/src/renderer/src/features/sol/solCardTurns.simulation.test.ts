// SOLUSDEV-330 P9: the Simulation panel's turns (a scene pick, a typed bench send), asserted on
// the request body that leaves the renderer and on the thread the store keeps. Split out of
// solCardTurns.test.ts; only the network and the chat's REST reads are stand-ins.
import { act, renderHook } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createSolConversation } from './solApi'
import {
  BENCH_SCENE_REFUSED,
  sendBenchScene,
  sendBenchTyped,
  surfaceSettings
} from './solCardTurns'
import { resetSolChatSessions, selectSession, useSolChatStore, type ChatItem } from './solChatStore'
import { useSolSessionStore } from './solSessionStore'
import { useSolChat, type SolSurface } from './useSolChat'

vi.mock('./solApi', async (original) => ({
  ...(await original<typeof import('./solApi')>()),
  listSolTurns: vi.fn().mockResolvedValue([]),
  listSolConfirmations: vi.fn().mockResolvedValue([]),
  createSolConversation: vi.fn().mockResolvedValue({ id: 'c' })
}))
vi.mock('../preferences/preferencesStore', () => ({ preferencesForTurn: async () => null }))

const fetchMock = vi.fn()
const ok = (): Response =>
  ({
    ok: true,
    status: 200,
    body: new ReadableStream<Uint8Array>({ start: (c) => c.close() })
  }) as unknown as Response
const refused = (status: number, code: string): Response =>
  ({
    ok: false,
    status,
    body: null,
    text: async () => JSON.stringify({ error: { code, message: code } })
  }) as unknown as Response
const sent = (): { body: Record<string, unknown> }[] =>
  fetchMock.mock.calls.map(([, init]) => ({
    body: JSON.parse((init as RequestInit).body as string) as Record<string, unknown>
  }))

/** One reply of SOL's already in the thread. */
function seed(): void {
  const item: ChatItem = {
    id: 'local-a',
    role: 'assistant',
    content: 'Here.',
    citations: [],
    trace: [],
    pending: false,
    error: null,
    confirmations: [],
    artifacts: []
  }
  useSolChatStore.setState({
    sessions: {
      p: {
        conversationId: 'c',
        items: [item],
        contextUsed: null,
        creditsExhausted: false,
        streaming: false,
        status: 'ready'
      }
    }
  })
}

const items = (): readonly ChatItem[] => selectSession(useSolChatStore.getState(), 'p').items
const chatOn = (surface?: SolSurface): { current: ReturnType<typeof useSolChat> } =>
  renderHook(() => useSolChat('p', surface)).result
const FORCED = { action_mode: 'do', force_confirmation: true }
const tick = (): Promise<void> => act(async () => void (await new Promise((r) => setTimeout(r))))

beforeEach(() => {
  vi.clearAllMocks()
  resetSolChatSessions()
  useSolSessionStore.setState({ conversationByProject: { p: 'c' }, streaming: false })
  fetchMock.mockReset().mockImplementation(async () => ok())
  vi.stubGlobal('fetch', fetchMock)
})
afterEach(() => {
  vi.unstubAllGlobals()
})

describe('a scene pick (SOLUSDEV-330 P9)', () => {
  const SCENE = '0199e0a0-0000-7000-8000-000000000001'
  const BENCH = surfaceSettings('bench', 'guide')
  const pick = (): Promise<boolean> => sendBenchScene('p', SCENE, BENCH)

  it('posts the id alone, as Do with confirmation, on the bench surface, and draws the Solus line', async () => {
    await act(async () => void (await pick()))
    expect(sent().map((r) => r.body)).toEqual([{ scene: SCENE, surface: 'bench', ...FORCED }])
    expect(items().map((m) => [m.role, m.kind, m.content])).toEqual([
      ['user', 'notice', 'Solus told SOL which scene you picked.'],
      ['assistant', undefined, '']
    ])
  })

  it('waits for the live turn to settle instead of being dropped', async () => {
    let release: (response: Response) => void = () => undefined
    fetchMock.mockImplementationOnce(() => new Promise<Response>((resolve) => (release = resolve)))
    const chat = chatOn('bench')
    let first: Promise<boolean> = Promise.resolve(false)
    act(() => void (first = chat.current.send('hello', 'do')))
    await vi.waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(1))
    let second: Promise<boolean> = Promise.resolve(false)
    await act(async () => void ((second = pick()), await Promise.resolve()))
    expect(fetchMock).toHaveBeenCalledTimes(1)
    await act(async () => void (release(ok()), await first, await second))
    expect(sent()[1].body).toMatchObject({ scene: SCENE, surface: 'bench' })
  })

  it('is not sent when the store refuses the turn: no request, no line', async () => {
    fetchMock.mockImplementation(() => new Promise<Response>(() => undefined))
    for (const other of ['q1', 'q2', 'q3']) {
      useSolSessionStore.setState({ conversationByProject: { p: 'c', [other]: 'c' } })
      const chat = renderHook(() => useSolChat(other, 'bench')).result
      await act(async () => void (void chat.current.send('hold', 'do'), await tick()))
    }
    let went = true
    await act(async () => void (went = await pick()))
    const drewLine = items().some((m) => m.kind === 'notice')
    expect([went, fetchMock.mock.calls.length, drewLine]).toEqual([false, 3, false])
  })
})

const pickRefusable = (): Promise<boolean> =>
  sendBenchScene('p', '0199e0a0-0000-7000-8000-000000000001', surfaceSettings('bench', 'guide'))
/** The desktop's chat cache, so the rewrite after a refusal can be read. */
const write = vi.fn().mockResolvedValue({ ok: true })
const cached = (): string => String(write.mock.calls.at(-1)?.[2] ?? '')
const hasLine = (): boolean =>
  items().some((m) => m.content === 'Solus told SOL which scene you picked.')
function withCache(): void {
  beforeEach(() => {
    write.mockClear()
    ;(window as unknown as { solus?: unknown }).solus = {
      solChat: { read: vi.fn(), write, remove: vi.fn() }
    }
  })
  afterEach(() => {
    delete (window as unknown as { solus?: unknown }).solus
  })
}

describe('a scene pick the server refused (SOLUSDEV-330 P9)', () => {
  const pick = pickRefusable
  withCache()

  describe('with a 422', () => {
    it('takes its false line away and says the refusal in fixed words, cache included', async () => {
      seed()
      fetchMock.mockImplementationOnce(async () => refused(422, 'validation_error'))
      let went = true
      await act(async () => void (went = await pick()))
      expect(went).toBe(false)
      expect(items().map((m) => [m.id.startsWith('local-a') ? 'before' : m.role, m.error])).toEqual(
        [
          ['before', null],
          ['assistant', BENCH_SCENE_REFUSED]
        ]
      )
      expect(BENCH_SCENE_REFUSED).toBe('That scene is not available.')
      expect(hasLine()).toBe(false)
      expect(write).toHaveBeenCalled()
      expect(cached()).not.toContain('which scene you picked')
    })
  })
})

describe('a scene pick SOL was never told of (SOLUSDEV-330 P9)', () => {
  const pick = pickRefusable
  withCache()

  describe('with any other answer than a 2xx, SOL was told nothing', () => {
    it.each([
      [429, 'frequency_cap'],
      [402, 'insufficient_credits'],
      [409, 'conflict'],
      [503, 'source_unavailable']
    ])(
      'a %i takes the line away, cache included, and keeps the store’s own failure',
      async (status, code) => {
        seed()
        fetchMock.mockImplementationOnce(async () => refused(status, code))
        await act(async () => void (await pick()))
        const reply = items().at(-1)
        expect(items().map((m) => m.kind ?? m.role)).toEqual(['assistant', 'assistant'])
        expect(reply?.error).toBeTruthy()
        expect(reply?.error).not.toBe(BENCH_SCENE_REFUSED)
        expect(hasLine()).toBe(false)
        expect(write).toHaveBeenCalled()
        expect(cached()).not.toContain('which scene you picked')
      }
    )

    it('a network failure takes the line away and keeps the failure', async () => {
      seed()
      fetchMock.mockImplementationOnce(async () => Promise.reject(new TypeError('offline')))
      await act(async () => void (await pick()))
      const reply = items().at(-1)
      expect(reply?.error).toBeTruthy()
      expect(reply?.error).not.toBe(BENCH_SCENE_REFUSED)
      expect(hasLine()).toBe(false)
      expect(cached()).not.toContain('which scene you picked')
    })

    it('a conversation that could not be made (no request sent) takes the line away', async () => {
      useSolSessionStore.setState({ conversationByProject: {} })
      vi.mocked(createSolConversation).mockRejectedValueOnce(new Error('down'))
      await act(async () => void (await pick()))
      expect(fetchMock).not.toHaveBeenCalled()
      expect(items().map((m) => [m.role, Boolean(m.error)])).toEqual([['assistant', true]])
      expect(hasLine()).toBe(false)
    })
  })

  it('a 200 whose stream fails later keeps the line: the server was told', async () => {
    fetchMock.mockImplementationOnce(
      async () =>
        ({
          ok: true,
          status: 200,
          body: new ReadableStream<Uint8Array>({ start: (c) => c.error(new Error('cut')) })
        }) as unknown as Response
    )
    await act(async () => void (await pick()))
    expect(items().map((m) => [m.kind ?? m.role, Boolean(m.error)])).toEqual([
      ['notice', false],
      ['assistant', true]
    ])
  })
})

describe('a typed bench send from the Simulation panel (SOLUSDEV-330 P9)', () => {
  const BENCH = surfaceSettings('bench', 'guide')
  const typed = (): Promise<boolean> => sendBenchTyped('p', 'Run a scene on Live Bench.', BENCH)

  it('posts the fixed words as Do with confirmation on the bench surface, as a bubble', async () => {
    let went = false
    await act(async () => void (went = await typed()))
    expect(went).toBe(true)
    expect(sent().map((r) => r.body)).toEqual([
      { content: 'Run a scene on Live Bench.', mentions: [], surface: 'bench', ...FORCED }
    ])
    expect(items().map((m) => [m.role, m.content])).toEqual([
      ['user', 'Run a scene on Live Bench.'],
      ['assistant', '']
    ])
  })

  it('waits for a live turn to settle instead of being dropped with no word', async () => {
    let release: (response: Response) => void = () => undefined
    fetchMock.mockImplementationOnce(() => new Promise<Response>((resolve) => (release = resolve)))
    const chat = chatOn('bench')
    let first: Promise<boolean> = Promise.resolve(false)
    act(() => void (first = chat.current.send('hello', 'do')))
    await vi.waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(1))
    let second: Promise<boolean> = Promise.resolve(false)
    await act(async () => void ((second = typed()), await Promise.resolve()))
    expect(fetchMock).toHaveBeenCalledTimes(1)
    let went = false
    await act(async () => void (release(ok()), await first, (went = await second)))
    expect(went).toBe(true)
    expect(fetchMock).toHaveBeenCalledTimes(2)
    expect(sent()[1].body).toMatchObject({
      content: 'Run a scene on Live Bench.',
      surface: 'bench'
    })
  })
})

describe('the same typed bench send pressed again while the first still waits (SOLUSDEV-330 P9)', () => {
  const BENCH = surfaceSettings('bench', 'guide')
  const typed = (content = 'Run a scene on Live Bench.', projectId = 'p'): Promise<boolean> =>
    sendBenchTyped(projectId, content, BENCH)
  /** The person's own turn, streaming until `release` answers it. */
  async function holdLiveTurn(): Promise<{ release: () => Promise<void> }> {
    let answer: (response: Response) => void = () => undefined
    fetchMock.mockImplementationOnce(() => new Promise<Response>((resolve) => (answer = resolve)))
    const chat = chatOn('bench')
    let first: Promise<boolean> = Promise.resolve(false)
    act(() => void (first = chat.current.send('hello', 'do')))
    await vi.waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(1))
    return { release: () => act(async () => void (answer(ok()), await first)) }
  }
  const contents = (): unknown[] => sent().map((r) => r.body.content)

  it('is a no-op that resolves false at once; only the first goes', async () => {
    const live = await holdLiveTurn()
    const first = typed()
    let second: boolean | null = null
    await act(async () => void void typed().then((v) => (second = v)))
    expect(second).toBe(false)
    let went = false
    await live.release()
    await act(async () => void (went = await first))
    expect([went, contents()]).toEqual([true, ['hello', 'Run a scene on Live Bench.']])
  })

  it('does not hold back other words, nor the same words in another project', async () => {
    const live = await holdLiveTurn()
    const queued = [typed(), typed('Run the test t2 in sim.'), typed(undefined, 'q')]
    await live.release()
    let went: boolean[] = []
    await act(async () => void (went = await Promise.all(queued)))
    expect(went).toEqual([true, true, true])
    expect(contents()).toHaveLength(4)
  })

  it('once the first failed, the same words go again', async () => {
    fetchMock.mockImplementationOnce(async () => refused(500, 'internal'))
    let went = true
    await act(async () => void (went = await typed()))
    expect(went).toBe(false)
    await act(async () => void (went = await typed()))
    expect([went, contents()]).toEqual([
      true,
      ['Run a scene on Live Bench.', 'Run a scene on Live Bench.']
    ])
  })

  it('a wait abandoned by a sign-out leaves nothing behind: the same words go after', async () => {
    const live = await holdLiveTurn()
    const queued = typed()
    let went = true
    await act(async () => void (resetSolChatSessions(), (went = await queued)))
    expect(went).toBe(false)
    await live.release()
    await act(async () => void (went = await typed()))
    expect([went, contents()]).toEqual([true, ['hello', 'Run a scene on Live Bench.']])
  })
})

describe('the same scene pick pressed again while the first still waits (SOLUSDEV-330 P9)', () => {
  const SCENE = '0199e0a0-0000-7000-8000-000000000001'
  const OTHER = '0199e0a0-0000-7000-8000-000000000002'
  const BENCH = surfaceSettings('bench', 'guide')
  const pick = (scene = SCENE, projectId = 'p'): Promise<boolean> =>
    sendBenchScene(projectId, scene, BENCH)
  /** The person's own turn, streaming until `release` answers it. */
  async function holdLiveTurn(): Promise<{ release: () => Promise<void> }> {
    let answer: (response: Response) => void = () => undefined
    fetchMock.mockImplementationOnce(() => new Promise<Response>((resolve) => (answer = resolve)))
    const chat = chatOn('bench')
    let first: Promise<boolean> = Promise.resolve(false)
    act(() => void (first = chat.current.send('hello', 'do')))
    await vi.waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(1))
    return { release: () => act(async () => void (answer(ok()), await first)) }
  }
  const picked = (): unknown[] => sent().flatMap((r) => (r.body.scene ? [r.body.scene] : []))

  it('is a no-op that resolves false at once; only the first goes', async () => {
    const live = await holdLiveTurn()
    const first = pick()
    let second: boolean | null = null
    await act(async () => void void pick().then((v) => (second = v)))
    expect(second).toBe(false)
    let went = false
    await live.release()
    await act(async () => void (went = await first))
    expect([went, picked()]).toEqual([true, [SCENE]])
  })

  it('never holds back another scene, another project, or a typed send with the same text', async () => {
    const live = await holdLiveTurn()
    const queued = [pick(), pick(OTHER), pick(SCENE, 'q'), sendBenchTyped('p', SCENE, BENCH)]
    await live.release()
    let went: boolean[] = []
    await act(async () => void (went = await Promise.all(queued)))
    expect(went).toEqual([true, true, true, true])
    // Project q has no live turn, so its pick goes at once: compare without order.
    expect([...picked()].sort()).toEqual([SCENE, SCENE, OTHER])
    expect(sent().filter((r) => r.body.content === SCENE)).toHaveLength(1)
  })

  it('once the first was refused, the same pick goes again', async () => {
    fetchMock.mockImplementationOnce(async () => refused(422, 'validation_error'))
    let went = true
    await act(async () => void (went = await pick()))
    expect(went).toBe(false)
    await act(async () => void (went = await pick()))
    expect([went, picked()]).toEqual([true, [SCENE, SCENE]])
  })

  it('a wait abandoned by a sign-out leaves nothing behind: the same pick goes after', async () => {
    const live = await holdLiveTurn()
    const queued = pick()
    let went = true
    await act(async () => void (resetSolChatSessions(), (went = await queued)))
    expect(went).toBe(false)
    await live.release()
    await act(async () => void (went = await pick()))
    expect([went, picked()]).toEqual([true, [SCENE]])
  })
})
