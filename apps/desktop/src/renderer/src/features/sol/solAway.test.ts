// Who is watching the SOL thread: the SOL page, or the SOL sidebar open on the current screen.
import { beforeEach, describe, expect, it } from 'vitest'
import { useWorkspaceStore } from '../../store/workspaceStore'
import { useShellStore, type MainScreen } from '../workspace/shellStore'
import { useSolSidebarStore } from './sidebar/solSidebarStore'
import { ApiError } from '../../lib/api/envelope.types'
import { declinedBenchNotice, userIsWatching } from './solAway'

function on(screen: MainScreen, sidebarOpen: boolean): boolean {
  useShellStore.setState({ lastMain: screen })
  useSolSidebarStore.getState().setOpen(sidebarOpen)
  return userIsWatching('p1')
}

beforeEach(() => {
  useSolSidebarStore.getState().reset()
  useWorkspaceStore.setState({ project: { id: 'p1', name: 'Rover' } })
})

describe('userIsWatching', () => {
  it('is true on the SOL page, whatever the sidebar’s flag says', () => {
    expect(on('sol', false)).toBe(true)
  })

  it('is true with the sidebar open on the current screen', () => {
    expect(on('hardware', true)).toBe(true)
    expect(on('home', true)).toBe(true)
  })

  it('is false on Hardware with the sidebar closed', () => {
    expect(on('hardware', false)).toBe(false)
  })

  it('is false for another project’s thread', () => {
    useWorkspaceStore.setState({ project: { id: 'p2', name: 'Other' } })
    expect(on('sol', true)).toBe(false)
  })
})

// live-bench.md Appendix D: a bench notice the server declines (409, 422, 503) is silent.
describe('declinedBenchNotice', () => {
  const BENCH = { kind: 'bench' as const }
  const refusal = (status: number): ApiError => new ApiError(status, 'code', 'message')

  it.each([409, 422, 503])('is true for a bench notice refused with %i', (status) => {
    expect(declinedBenchNotice(BENCH, refusal(status))).toBe(true)
  })

  it('is false for any other status, a transport failure or no error', () => {
    expect(declinedBenchNotice(BENCH, refusal(500))).toBe(false)
    expect(declinedBenchNotice(BENCH, refusal(402))).toBe(false)
    expect(declinedBenchNotice(BENCH, new TypeError('Failed to fetch'))).toBe(false)
    expect(declinedBenchNotice(BENCH, undefined)).toBe(false)
  })

  it('is false for a device notice and for a turn that is no notice: the Hardware page keeps its toast', () => {
    expect(declinedBenchNotice({ kind: 'device' }, refusal(409))).toBe(false)
    expect(declinedBenchNotice(undefined, refusal(409))).toBe(false)
  })
})
