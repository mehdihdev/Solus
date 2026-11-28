// SOLUSDEV-330 P2 fixes: a bench notice nobody wants any more, or one the server declines, leaves
// nothing behind (live-bench.md Appendix D, sol-sidebar.md "On Live Bench"): no line, no request
// when it is dropped before its turn, and no away toast when it is declined. Split from
// solCardTurns.test.ts, which is near its size limit.
import { act, renderHook } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { useWorkspaceStore } from '../../store/workspaceStore'
import { useShellStore, type ShellToast } from '../workspace/shellStore'
import { resetSolChatSessions, selectSession, useSolChatStore, type ChatItem } from './solChatStore'
import { useSolSessionStore } from './solSessionStore'
import { useSolSidebarStore } from './sidebar/solSidebarStore'
import { useSolChat } from './useSolChat'

vi.mock('./solApi', async (original) => ({
  ...(await original<typeof import('./solApi')>()),
  listSolTurns: vi.fn().mockResolvedValue([]),
  listSolConfirmations: vi.fn().mockResolvedValue([]),
  createSolConversation: vi.fn().mockResolvedValue({ id: 'c' })
}))
vi.mock('../preferences/preferencesStore', () => ({ preferencesForTurn: async () => null }))

const REF = '3f1c2b4a-5d6e-4f70-8a9b-0c1d2e3f4a5b'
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

const items = (): readonly ChatItem[] => selectSession(useSolChatStore.getState(), 'p').items
const chatOn = (): { current: ReturnType<typeof useSolChat> } =>
  renderHook(() => useSolChat('p', 'bench')).result
const noticeBodies = (): unknown[] =>
  fetchMock.mock.calls
    .map(([, init]) => JSON.parse((init as RequestInit).body as string) as { notice?: unknown })
    .flatMap((body) => (body.notice === undefined ? [] : [body.notice]))

beforeEach(() => {
  vi.clearAllMocks()
  resetSolChatSessions()
  useShellStore.getState().reset()
  useWorkspaceStore.setState({ project: null })
  useSolSessionStore.setState({ conversationByProject: { p: 'c' }, streaming: false })
  fetchMock.mockReset().mockImplementation(async () => ok())
  vi.stubGlobal('fetch', fetchMock)
})

describe('a bench notice queued behind a live turn', () => {
  /** A typed turn that hangs until released, and a notice queued behind it. */
  async function queued(stillWanted?: () => boolean): Promise<{
    release: () => Promise<boolean>
  }> {
    let resolve: (response: Response) => void = () => undefined
    fetchMock.mockImplementationOnce(() => new Promise<Response>((r) => (resolve = r)))
    const chat = chatOn()
    let first: Promise<boolean> = Promise.resolve(false)
    act(() => {
      first = chat.current.send('hello', 'do')
    })
    await vi.waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(1))
    let notice: Promise<boolean> = Promise.resolve(false)
    await act(async () => {
      notice = chat.current.sendBenchNotice('finding', REF, stillWanted)
      await Promise.resolve()
    })
    expect(fetchMock).toHaveBeenCalledTimes(1)
    return {
      release: async () => {
        let told = true
        await act(async () => {
          resolve(ok())
          await first
          told = await notice
        })
        return told
      }
    }
  }

  it('is dropped when it is no longer wanted by the time its turn comes: no line, no request', async () => {
    let wanted = true
    const { release } = await queued(() => wanted)
    wanted = false
    expect(await release()).toBe(false)
    expect(fetchMock).toHaveBeenCalledTimes(1)
    expect(noticeBodies()).toEqual([])
    expect(items().some((m) => m.kind === 'notice')).toBe(false)
  })

  it('still goes after the live turn while it is wanted', async () => {
    const { release } = await queued(() => true)
    expect(await release()).toBe(true)
    expect(noticeBodies()).toEqual([{ kind: 'bench', event: 'finding', ref: REF }])
  })

  it('still goes after the live turn when the caller gives no check', async () => {
    const { release } = await queued()
    expect(await release()).toBe(true)
    expect(noticeBodies()).toHaveLength(1)
  })

  it('is asked once, when its turn comes, not when it is queued', async () => {
    const stillWanted = vi.fn(() => true)
    const { release } = await queued(stillWanted)
    expect(stillWanted).not.toHaveBeenCalled()
    await release()
    expect(stillWanted).toHaveBeenCalledTimes(1)
  })
})

describe('a bench notice and the away toast', () => {
  const GENUINE: ShellToast = {
    kind: 'ok',
    title: 'SOL replied',
    body: '“hello” — open SOL to read it.'
  }

  beforeEach(() => {
    useWorkspaceStore.setState({ project: { id: 'p' } as never })
    useShellStore.setState({ lastMain: 'bench', toast: null })
    useSolSidebarStore.getState().setOpen(false)
  })

  const tell = async (): Promise<void> => {
    const chat = chatOn()
    await act(async () => void (await chat.current.sendBenchNotice('finding', REF)))
  }

  it.each([
    [409, 'notice_capped'],
    [409, 'notice_debounced'],
    [422, 'validation_error'],
    [503, 'source_unavailable']
  ])('declined with %i %s, it raises no toast and leaves nothing', async (status, code) => {
    fetchMock.mockImplementation(async () => refused(status, code))
    await tell()
    expect(useShellStore.getState().toast).toBeNull()
    expect(items()).toEqual([])
  })

  it('declined, it leaves a toast already up as it was', async () => {
    useShellStore.setState({ toast: GENUINE })
    fetchMock.mockImplementation(async () => refused(409, 'notice_capped'))
    await tell()
    expect(useShellStore.getState().toast).toBe(GENUINE)
  })

  it('failed on the server, it still says so in a toast', async () => {
    fetchMock.mockImplementation(async () => refused(500, 'internal_error'))
    await tell()
    expect(useShellStore.getState().toast).toMatchObject({ kind: 'warn', title: 'SOL turn failed' })
  })

  it('told, it still raises the reply toast', async () => {
    await tell()
    expect(useShellStore.getState().toast).toMatchObject({ kind: 'ok', title: 'SOL replied' })
  })
})
