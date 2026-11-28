// SOLUSDEV-330 P5b round 2, R5 ruling 1 and 2 (live pass 6 D15, decision 35): the bench's last
// good session list outlives the bench screen, scoped as the camera host's feed is (the workspace
// session generation, the project, the account). It holds one list at most; another project,
// another account and a sign-out drop it.
import { afterEach, beforeEach, describe, expect, it } from 'vitest'
import type { BenchSession } from '../../../lib/api/resources'
import { useAuthStore } from '../../../store/authStore'
import { useWorkspaceStore } from '../../../store/workspaceStore'
import { workspaceSessionGeneration } from '../../graph/workspaceSession'
import {
  keptBenchList,
  listedAfter,
  useBenchSessionListStore,
  type BenchListScope
} from './benchSessionListStore'

const BSLS_T0 = Date.parse('2026-11-22T10:00:00Z')
const bslsSession = (id: string, status: BenchSession['status'] = 'active'): BenchSession =>
  ({ id, status }) as BenchSession
const bslsScope = (extra: Partial<BenchListScope> = {}): BenchListScope => ({
  generation: workspaceSessionGeneration(),
  projectId: 'p1',
  email: 'a@example.test',
  ...extra
})

beforeEach(() => {
  useAuthStore.setState({ status: 'authenticated', user: { email: 'a@example.test' } })
  useWorkspaceStore.setState({ project: { id: 'p1', name: 'Rover' } })
  useBenchSessionListStore.getState().drop()
})

afterEach(() => {
  useBenchSessionListStore.getState().drop()
})

describe('benchSessionListStore: what it keeps', () => {
  it('gives the kept list back in the same scope, with the time it was read', () => {
    const sessions = [bslsSession('s1')]
    useBenchSessionListStore.getState().keep(bslsScope(), sessions, BSLS_T0)

    expect(keptBenchList(bslsScope())).toEqual({
      scope: bslsScope(),
      sessions,
      readAt: BSLS_T0
    })
  })

  it.each([
    ['another project', { projectId: 'p2' }],
    ['another account', { email: 'b@example.test' }],
    ['another generation', { generation: workspaceSessionGeneration() + 1 }]
  ])('gives nothing for %s', (_name, other) => {
    useBenchSessionListStore.getState().keep(bslsScope(), [bslsSession('s1')], BSLS_T0)

    expect(keptBenchList(bslsScope(other))).toBeNull()
  })

  it('takes nothing of an older generation', () => {
    const old = bslsScope({ generation: workspaceSessionGeneration() - 1 })
    useBenchSessionListStore.getState().keep(old, [bslsSession('s1')], BSLS_T0)

    expect(useBenchSessionListStore.getState().kept).toBeNull()
  })

  it("holds one project's list at most", () => {
    const { keep } = useBenchSessionListStore.getState()
    keep(bslsScope(), [bslsSession('s1')], BSLS_T0)
    keep(bslsScope({ projectId: 'p2' }), [bslsSession('s2')], BSLS_T0 + 1)

    expect(keptBenchList(bslsScope())).toBeNull()
    expect(keptBenchList(bslsScope({ projectId: 'p2' }))?.sessions).toEqual([bslsSession('s2')])
  })

  it('an answer lists an ended session only if the kept list of its scope showed it', () => {
    const { keep, keepAnswer } = useBenchSessionListStore.getState()
    keep(bslsScope(), [bslsSession('shown')], BSLS_T0)
    keepAnswer(
      bslsScope(),
      [bslsSession('shown', 'ended'), bslsSession('unseen', 'ended'), bslsSession('new')],
      BSLS_T0 + 5_000
    )

    expect(keptBenchList(bslsScope())).toEqual({
      scope: bslsScope(),
      sessions: [bslsSession('shown', 'ended'), bslsSession('new')],
      readAt: BSLS_T0 + 5_000
    })
  })
})

describe('benchSessionListStore: what drops it', () => {
  const kept = (): void =>
    useBenchSessionListStore.getState().keep(bslsScope(), [bslsSession('s1')], BSLS_T0)

  it('drops it on drop', () => {
    kept()
    useBenchSessionListStore.getState().drop()
    expect(useBenchSessionListStore.getState().kept).toBeNull()
  })

  it('drops it on a sign-out', () => {
    kept()
    useAuthStore.setState({ status: 'unauthenticated', user: null })
    expect(useBenchSessionListStore.getState().kept).toBeNull()
  })

  it('drops it on another account', () => {
    kept()
    useAuthStore.setState({ user: { email: 'b@example.test' } })
    expect(useBenchSessionListStore.getState().kept).toBeNull()
  })

  it('drops it on another project, even one switched back from', () => {
    kept()
    useWorkspaceStore.setState({ project: { id: 'p2', name: 'Other' } })
    useWorkspaceStore.setState({ project: { id: 'p1', name: 'Rover' } })
    expect(useBenchSessionListStore.getState().kept).toBeNull()
  })

  it('keeps it through a change that is no boundary', () => {
    kept()
    useAuthStore.setState({ accessToken: 'renewed' })
    useWorkspaceStore.setState({ linked: true })
    expect(keptBenchList(bslsScope())?.sessions).toEqual([bslsSession('s1')])
  })
})

describe('listedAfter', () => {
  it('keeps every session that is not ended, and an ended one the list before showed', () => {
    expect(
      listedAfter(
        [bslsSession('a')],
        [bslsSession('a', 'ended'), bslsSession('b', 'ended'), bslsSession('c')]
      )
    ).toEqual([bslsSession('a', 'ended'), bslsSession('c')])
    expect(listedAfter([], [])).toEqual([])
  })
})
