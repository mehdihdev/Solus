// SOLUSDEV-330 P2-11 — the bench's findings (live-bench.md §10, Appendix B): one open-findings
// read per root on the bench (a lone part is its own root), never per window; a finding counts
// when one of its subjects is on the bench (or its robot is); a failed read is unavailable.
import { act, renderHook, waitFor } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { api } from '../../../lib/api/client'
import type { Finding } from '../../../lib/api/findings'
import * as findingsApi from '../../../lib/api/findings'
import { useAuthStore } from '../../../store/authStore'
import { resetLiveRevisions } from '../../../store/liveRevisionStore'
import { useWorkspaceStore } from '../../../store/workspaceStore'
import type { BenchItem, BenchPart, PartView } from '../benchScreen.types'
import { tagOf, useBenchFindingFocusStore } from './benchFindingFocusStore'
import { useBenchFindings } from './useBenchFindings'
import { benchClockNow } from './useRobotFindings'

vi.mock('../../../lib/api/findings', () => ({ listFindings: vi.fn() }))

const ROVER = 'rover'

const view = (id: string, extra: Partial<PartView> = {}): PartView => ({
  entity_id: id,
  name: id,
  model: null,
  root_id: ROVER,
  robot_id: ROVER,
  robot_name: 'Rover',
  robot_in_graph: true,
  in_graph: true,
  plain: false,
  device_keys: [],
  channels: [],
  limits: [],
  bands: [],
  status: { kind: 'connected', at: null, session_id: 's1' },
  subassembly: null,
  cad_node_id: null,
  truncated: false,
  ...extra
})

const part = (id: string, extra: Partial<PartView> = {}): BenchPart => ({
  partId: id,
  itemId: extra.root_id ?? ROVER,
  addedAt: 1,
  view: view(id, extra),
  kind: 'scalar'
})

const lonePart = (id: string): BenchPart =>
  part(id, { root_id: id, robot_id: null, robot_name: null, robot_in_graph: null })

const finding = (id: string, over: Partial<Finding> = {}): Finding => ({
  id,
  rule_id: 'rule',
  severity: 'warning',
  source: 'observer',
  status: 'open',
  headline: 'h',
  explanation: '',
  detail: null,
  subjects: ['elbow'],
  evidence: {},
  count: 1,
  first_seen: '2026-11-18T10:00:00+00:00',
  last_seen: '2026-11-18T10:00:00+00:00',
  matrix_cell: null,
  domain: null,
  dismissed_until: null,
  created_at: '',
  updated_at: '',
  ...over
})

const at = (seconds: number): string => `2026-11-18T10:00:${String(seconds).padStart(2, '0')}+00:00`

/** The read of each root, by the `robot` filter. */
function serve(byRoot: Record<string, Finding[] | Error>): void {
  vi.mocked(findingsApi.listFindings).mockImplementation(async (_project, filters) => {
    const answer = byRoot[filters?.robot ?? ''] ?? []
    if (answer instanceof Error) throw answer
    return answer
  })
}

const tag = (id: string): string | null => tagOf(id)(useBenchFindingFocusStore.getState())

beforeEach(() => {
  vi.clearAllMocks()
  resetLiveRevisions()
  useAuthStore.setState({ status: 'authenticated', accessToken: null, user: { email: 'a@b.c' } })
  useWorkspaceStore.setState({ linked: true, project: { id: 'p1', name: 'P' } })
  useBenchFindingFocusStore.getState().resetScope()
})

describe('useBenchFindings: roots and subjects', () => {
  it('reads once per distinct root, and a lone part with no robot lists its findings', async () => {
    serve({
      [ROVER]: [finding('f1')],
      imu: [finding('f2', { subjects: ['imu'], robot_id: 'imu' })]
    })
    const parts = [part('elbow'), part('wrist'), lonePart('imu')]
    const { result } = renderHook(() => useBenchFindings('p1', parts))
    await waitFor(() => expect(result.current.status).toBe('ready'))
    expect(findingsApi.listFindings).toHaveBeenCalledTimes(2)
    expect(findingsApi.listFindings).toHaveBeenCalledWith('p1', { status: 'open', robot: ROVER })
    expect(findingsApi.listFindings).toHaveBeenCalledWith('p1', { status: 'open', robot: 'imu' })
    expect(result.current.findings.map((f) => f.id)).toEqual(['f1', 'f2'])
    expect(result.current.byPart.get('imu')?.map((f) => f.id)).toEqual(['f2'])
  })

  it('drops findings with no subject on the bench, and maps the rest to their parts', async () => {
    serve({
      [ROVER]: [
        finding('on-elbow', { subjects: ['elbow', 'bus'] }),
        finding('off-bench', { subjects: ['shoulder'], robot_id: null }),
        finding('other-robot', { subjects: ['shoulder'], robot_id: 'crane' }),
        finding('on-robot', { subjects: ['shoulder'], robot_id: ROVER }),
        finding('both', { subjects: ['wrist', 'elbow'] })
      ]
    })
    const { result } = renderHook(() => useBenchFindings('p1', [part('elbow'), part('wrist')]))
    await waitFor(() => expect(result.current.status).toBe('ready'))
    // The robot is on the bench through its parts only: its robot-level finding is not the bench's.
    expect(result.current.findings.map((f) => f.id)).toEqual(['on-elbow', 'both'])
    expect(result.current.byPart.get('elbow')?.map((f) => f.id)).toEqual(['on-elbow', 'both'])
    expect(result.current.byPart.get('wrist')?.map((f) => f.id)).toEqual(['both'])
    expect(result.current.byPart.has('shoulder')).toBe(false)
  })
})

describe('useBenchFindings: roots and subjects, a robot picked or whole', () => {
  describe('a robot on the bench through picked parts, or as a whole (entry 305)', () => {
    const FINDINGS = [
      finding('on-servo3', { subjects: ['servo3'], robot_id: ROVER }),
      finding('on-servo1', { subjects: ['servo1'], robot_id: ROVER }),
      finding('on-robot', { subjects: [ROVER], robot_id: ROVER })
    ]
    const robotItem = (partIds?: string[]): BenchItem => ({
      id: ROVER,
      kind: 'robot',
      ...(partIds ? { part_ids: partIds } : {}),
      via: 'menu',
      added_at: 1
    })

    it('holds only the findings of the picked parts when the robot item picks parts', async () => {
      serve({ [ROVER]: FINDINGS })
      const items = [robotItem(['servo3'])]
      const { result } = renderHook(() => useBenchFindings('p1', [part('servo3')], items))
      await waitFor(() => expect(result.current.status).toBe('ready'))
      expect(result.current.findings.map((f) => f.id)).toEqual(['on-servo3'])
      expect(result.current.byPart.get('servo3')?.map((f) => f.id)).toEqual(['on-servo3'])
      await waitFor(() => expect(tag('on-servo3')).toBe('F1'))
      expect(tag('on-servo1')).toBeNull()
      expect(tag('on-robot')).toBeNull()
    })

    it('holds every finding of the robot when the robot is on the bench as a whole', async () => {
      serve({ [ROVER]: FINDINGS })
      const parts = [part('servo1'), part('servo3')]
      const { result } = renderHook(() => useBenchFindings('p1', parts, [robotItem()]))
      await waitFor(() => expect(result.current.status).toBe('ready'))
      expect(result.current.findings.map((f) => f.id)).toEqual([
        'on-servo3',
        'on-servo1',
        'on-robot'
      ])
    })

    it('holds the robot-level findings when the robot is whole on the bench beside a picked item', async () => {
      serve({ [ROVER]: FINDINGS })
      const items = [robotItem(['servo3']), { ...robotItem(), added_at: 2 }]
      const parts = [part('servo3'), part('servo1')]
      const { result } = renderHook(() => useBenchFindings('p1', parts, items))
      await waitFor(() => expect(result.current.status).toBe('ready'))
      expect(result.current.findings.map((f) => f.id)).toEqual([
        'on-servo3',
        'on-servo1',
        'on-robot'
      ])
    })
  })

  it('lists a finding two roots both return once', async () => {
    const shared = finding('shared', { subjects: ['elbow', 'imu'] })
    serve({ [ROVER]: [shared], imu: [shared] })
    const { result } = renderHook(() => useBenchFindings('p1', [part('elbow'), lonePart('imu')]))
    await waitFor(() => expect(result.current.status).toBe('ready'))
    expect(result.current.findings.map((f) => f.id)).toEqual(['shared'])
  })
})

describe('useBenchFindings: tags, status and reads', () => {
  it('takes the tags from the focus store in time order, and a resolved finding keeps its tag', async () => {
    serve({
      [ROVER]: [
        finding('late', { first_seen: at(9) }),
        finding('early', { first_seen: at(1) }),
        finding('off', { subjects: ['shoulder'], robot_id: null, first_seen: at(0) })
      ]
    })
    const { result } = renderHook(() => useBenchFindings('p1', [part('elbow')]))
    await waitFor(() => expect(tag('late')).toBe('F2'))
    expect(tag('early')).toBe('F1')
    expect(tag('off')).toBeNull()
    serve({
      [ROVER]: [finding('late', { first_seen: at(9) }), finding('new', { first_seen: at(0) })]
    })
    act(() => result.current.refetch())
    await waitFor(() => expect(tag('new')).toBe('F3'))
    expect(result.current.findings.map((f) => f.id)).toEqual(['late', 'new'])
    expect(tag('early')).toBe('F1')
    expect(tag('late')).toBe('F2')
  })

  it('tags the same open findings again from F1 after the scope is reset', async () => {
    serve({ [ROVER]: [finding('f1', { first_seen: at(5) }), finding('f2', { first_seen: at(1) })] })
    const { result } = renderHook(() => useBenchFindings('p1', [part('elbow')]))
    await waitFor(() => expect(tag('f1')).toBe('F2'))
    act(() => useBenchFindingFocusStore.getState().resetScope())
    await waitFor(() => expect(tag('f2')).toBe('F1'))
    expect(tag('f1')).toBe('F2')
    act(() => result.current.refetch())
    await waitFor(() => expect(result.current.status).toBe('ready'))
    expect(tag('f2')).toBe('F1')
    expect(useBenchFindingFocusStore.getState().tags.size).toBe(2)
  })

  it('reads a failed read as unavailable, never as no findings', async () => {
    serve({ [ROVER]: new Error('offline'), imu: [finding('f2', { subjects: ['imu'] })] })
    const { result } = renderHook(() => useBenchFindings('p1', [part('elbow'), lonePart('imu')]))
    await waitFor(() => expect(result.current.status).toBe('unavailable'))
    expect(result.current.findings.map((f) => f.id)).toEqual(['f2'])
    serve({ [ROVER]: new Error('offline') })
    const alone = renderHook(() => useBenchFindings('p1', [part('elbow')]))
    await waitFor(() => expect(alone.result.current.status).toBe('unavailable'))
    expect(alone.result.current.findings).toEqual([])
  })

  it('is loading until every root has answered', async () => {
    vi.mocked(findingsApi.listFindings).mockReturnValue(new Promise<Finding[]>(() => undefined))
    const { result } = renderHook(() => useBenchFindings('p1', [part('elbow')]))
    expect(result.current.status).toBe('loading')
    expect(result.current.findings).toEqual([])
  })

  it('makes no read per window: parts that join a root read it once more, then nothing more', async () => {
    serve({ [ROVER]: [finding('f1')] })
    const { result, rerender } = renderHook(({ parts }) => useBenchFindings('p1', parts), {
      initialProps: { parts: [part('elbow')] }
    })
    await waitFor(() => expect(result.current.status).toBe('ready'))
    rerender({ parts: [part('elbow'), part('wrist'), part('base')] })
    rerender({ parts: [part('elbow'), part('wrist'), part('base')] })
    await waitFor(() => expect(findingsApi.listFindings).toHaveBeenCalledTimes(2))
    // A part taken off reads nothing; put back, it joins again and its root is read again.
    rerender({ parts: [part('elbow'), part('wrist')] })
    expect(findingsApi.listFindings).toHaveBeenCalledTimes(2)
    rerender({ parts: [part('elbow'), part('wrist'), part('base')] })
    await waitFor(() => expect(findingsApi.listFindings).toHaveBeenCalledTimes(3))
  })

  it('reads nothing with an empty bench and reads as ready with no findings', () => {
    const { result } = renderHook(() => useBenchFindings('p1', []))
    expect(findingsApi.listFindings).not.toHaveBeenCalled()
    expect(result.current.status).toBe('ready')
    expect(result.current.findings).toEqual([])
    expect(result.current.byPart.size).toBe(0)
  })
})

// SOLUSDEV-330 P6-21 (spec 1.14a, decision 37): a recording's findings are left out by the server's
// two shared reads, so the bench keeps no rule of its own: it asks nothing new and drops nothing.
describe('useBenchFindings: the recorded rule lives on the server only', () => {
  it('reads GET /findings with status, robot and limit only, and keeps every row answered', async () => {
    const actual = await vi.importActual<typeof findingsApi>('../../../lib/api/findings')
    vi.mocked(findingsApi.listFindings).mockImplementation(actual.listFindings)
    const recorded = finding('recorded', { evidence: { recorded: true, session_id: 'r1' } })
    const requestPage = vi
      .spyOn(api, 'requestPage')
      .mockResolvedValue({ data: [finding('live'), recorded], meta: {} })
    try {
      const { result } = renderHook(() => useBenchFindings('p1', [part('elbow')]))
      await waitFor(() => expect(result.current.status).toBe('ready'))
      expect(requestPage).toHaveBeenCalledTimes(1)
      const [route, query] = String(requestPage.mock.calls[0]?.[0]).split('?')
      expect(route).toBe('/projects/p1/findings')
      const params = new URLSearchParams(query)
      expect([...params.keys()].sort()).toEqual(['limit', 'robot', 'status'])
      expect(Object.fromEntries(params)).toEqual({ status: 'open', robot: ROVER, limit: '500' })
      expect(result.current.findings.map((f) => f.id)).toEqual(['live', 'recorded'])
    } finally {
      requestPage.mockRestore()
    }
  })
})

describe('useBenchFindings: a read issued after a part joined (entry 701)', () => {
  it('serves the time its read was issued, a read issued after a part joined', async () => {
    serve({ [ROVER]: [finding('f1')] })
    const { result, rerender } = renderHook(({ parts }) => useBenchFindings('p1', parts), {
      initialProps: { parts: [part('elbow')] }
    })
    await waitFor(() => expect(result.current.status).toBe('ready'))
    const first = result.current.issuedAt ?? 0
    const joined = benchClockNow()
    expect(joined).toBeGreaterThan(first)
    rerender({ parts: [part('elbow'), part('wrist')] })
    // The read of before is still shown while the new one is in flight.
    expect(result.current).toMatchObject({ status: 'ready', issuedAt: first })
    await waitFor(() => expect(result.current.issuedAt).toBeGreaterThan(joined))
  })

  it('drops the read of an emptied bench: the same robot put back waits for a new read', async () => {
    serve({ [ROVER]: [finding('old')] })
    const { result, rerender } = renderHook(({ parts }) => useBenchFindings('p1', parts), {
      initialProps: { parts: [part('elbow')] }
    })
    await waitFor(() => expect(result.current.findings.map((f) => f.id)).toEqual(['old']))
    rerender({ parts: [] })
    vi.mocked(findingsApi.listFindings).mockReturnValue(new Promise<Finding[]>(() => undefined))
    rerender({ parts: [part('servo3', {}), part('elbow')] })
    expect(result.current).toMatchObject({ status: 'loading', findings: [], issuedAt: null })
  })

  it('reads a robot afresh when it becomes whole with no new part on the bench (entry 801)', async () => {
    serve({ [ROVER]: [finding('f1')] })
    const parts = [part('elbow'), part('wrist')]
    const picked: BenchItem = {
      id: ROVER,
      kind: 'robot',
      part_ids: ['elbow', 'wrist'],
      via: 'menu',
      added_at: 1
    }
    const { result, rerender } = renderHook(({ items }) => useBenchFindings('p1', parts, items), {
      initialProps: { items: [picked] }
    })
    await waitFor(() => expect(result.current.status).toBe('ready'))
    expect(findingsApi.listFindings).toHaveBeenCalledTimes(1)
    const first = result.current.issuedAt ?? 0
    const joined = benchClockNow()
    rerender({ items: [{ id: ROVER, kind: 'robot', via: 'menu', added_at: 1 }] })
    await waitFor(() => expect(findingsApi.listFindings).toHaveBeenCalledTimes(2))
    await waitFor(() => expect(result.current.issuedAt).toBeGreaterThan(joined))
    expect(joined).toBeGreaterThan(first)
    // The same whole robot, rendered again, reads nothing more.
    rerender({ items: [{ id: ROVER, kind: 'robot', via: 'menu', added_at: 1 }] })
    expect(findingsApi.listFindings).toHaveBeenCalledTimes(2)
  })
})
