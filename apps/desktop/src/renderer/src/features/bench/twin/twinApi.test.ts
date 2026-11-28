// SOLUSDEV-330 P8-12: the twin's client (spec 1.13 to 1.15). Every read is decoded strictly: an
// unknown key or word, a list past its bound or a reference that names no row refuses the read.
import { describe, expect, it, vi } from 'vitest'
import type { ApiClient } from '../../../lib/api/client'
import { ApiError } from '../../../lib/api/envelope.types'
import {
  TWIN_UNIT_FACTOR,
  decodeTwin,
  decodeTwinMesh,
  fetchTwinMesh,
  getCadNodes,
  getRunTwin,
  getTwin,
  putRunTwin,
  requestTwinMeshes
} from './twinApi'

const BASE = 'https://api.example.invalid/api/v1'
const uuid = (n: number): string => `00000000-0000-4000-8000-${String(n).padStart(12, '0')}`
const ROOT = uuid(1)
const BASE_BODY = uuid(2)
const ARM = uuid(3)
const JOINT = uuid(4)
const GROUP = uuid(5)
const PART = uuid(6)
const MESH = uuid(7)
const IDENTITY = [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1]

type Wire = Record<string, unknown>

/** A `TwinOut` as the server dumps it (1.4), every field present. */
const wireTwin = (): Wire => ({
  roots: [{ id: ROOT, name: 'Arm assembly', kind: 'cad', robot_id: null, scene_model_id: null }],
  bodies: [
    {
      cad_node_id: BASE_BODY,
      name: 'base',
      root_id: ROOT,
      group_id: null,
      parent_body: null,
      joint_id: null,
      matrix: IDENTITY,
      bbox_min_m: [0, 0, 0],
      bbox_max_m: [0.1, 0.1, 0.05],
      mesh: { mesh_id: MESH, key: 'M0/base', status: 'ready', triangles: 120 },
      reason: null,
      linked_part_id: null
    },
    {
      cad_node_id: ARM,
      name: 'upper arm',
      root_id: ROOT,
      group_id: GROUP,
      parent_body: BASE_BODY,
      joint_id: JOINT,
      matrix: [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0.05, 0, 0, 0, 1],
      bbox_min_m: null,
      bbox_max_m: null,
      mesh: null,
      reason: 'preparing',
      linked_part_id: PART
    }
  ],
  joints: [
    {
      id: JOINT,
      kind: 'revolute',
      parent_body: BASE_BODY,
      child_body: ARM,
      axis: [0, 0, 1],
      origin_m: [0, 0, 0.05],
      from_mate_order: true
    }
  ],
  groups: [{ id: GROUP, name: 'Arm' }],
  bindings: [
    {
      part_id: PART,
      cad_node_id: ARM,
      joint_id: JOINT,
      channel: 'shoulder.position',
      zero: 0,
      direction: 1,
      zero_state: 'not_confirmed',
      lower: -90,
      upper: 90,
      status: 'bound',
      reason: null
    }
  ],
  links: [
    {
      state: 'broken',
      cad_node_id: uuid(8),
      name: 'gripper',
      reason: 'removed_from_cad',
      broken_at: '2026-11-20T10:00:00Z'
    }
  ],
  synced_at: '2026-11-19T08:30:00Z',
  cut: 0,
  pinned: false
})

const list = (twin: Wire, key: string): Wire[] => twin[key] as Wire[]
/** The literal with one row of one list changed. */
const withRow = (key: string, index: number, change: Wire): Wire => {
  const twin = wireTwin()
  const rows = list(twin, key)
  return { ...twin, [key]: rows.map((row, at) => (at === index ? { ...row, ...change } : row)) }
}
const refuses = (raw: unknown): void => {
  expect(() => decodeTwin(raw)).toThrow(/Invalid twin/)
}

type FakeClient = ApiClient & { request: ReturnType<typeof vi.fn> }

function fakeClient(answer: unknown): FakeClient {
  return { request: vi.fn(async () => answer), requestPage: vi.fn() } as unknown as FakeClient
}

describe('decodeTwin', () => {
  it('reads the 1.4 literal into camelCase, every field mirrored', () => {
    const twin = decodeTwin(wireTwin())

    expect(twin.roots).toEqual([
      { id: ROOT, name: 'Arm assembly', kind: 'cad', robotId: null, sceneModelId: null }
    ])
    expect(twin.bodies[0]).toEqual({
      cadNodeId: BASE_BODY,
      name: 'base',
      rootId: ROOT,
      groupId: null,
      parentBody: null,
      jointId: null,
      matrix: IDENTITY,
      bboxMinM: [0, 0, 0],
      bboxMaxM: [0.1, 0.1, 0.05],
      mesh: { meshId: MESH, key: 'M0/base', status: 'ready', triangles: 120 },
      reason: null,
      linkedPartId: null
    })
    expect(twin.bodies[1]).toMatchObject({ parentBody: BASE_BODY, jointId: JOINT, groupId: GROUP })
    expect(twin.joints).toEqual([
      {
        id: JOINT,
        kind: 'revolute',
        parentBody: BASE_BODY,
        childBody: ARM,
        axis: [0, 0, 1],
        originM: [0, 0, 0.05],
        fromMateOrder: true
      }
    ])
    expect(twin.groups).toEqual([{ id: GROUP, name: 'Arm' }])
    expect(twin.bindings).toEqual([
      {
        partId: PART,
        cadNodeId: ARM,
        jointId: JOINT,
        channel: 'shoulder.position',
        zero: 0,
        direction: 1,
        zeroState: 'not_confirmed',
        lower: -90,
        upper: 90,
        status: 'bound',
        reason: null
      }
    ])
    expect(twin.links).toEqual([
      {
        state: 'broken',
        cadNodeId: uuid(8),
        name: 'gripper',
        reason: 'removed_from_cad',
        brokenAt: '2026-11-20T10:00:00Z'
      }
    ])
    expect(twin).toMatchObject({ syncedAt: '2026-11-19T08:30:00Z', cut: 0, pinned: false })
  })

  it('reads an empty twin and a pinned one', () => {
    const empty = {
      roots: [],
      bodies: [],
      joints: [],
      groups: [],
      bindings: [],
      links: [],
      synced_at: null,
      cut: 0,
      pinned: true
    }
    expect(decodeTwin(empty)).toMatchObject({ roots: [], bodies: [], syncedAt: null, pinned: true })
  })
})

describe('the keys and words of a twin', () => {
  it('refuses an unknown key at every level, and a missing one', () => {
    refuses({ ...wireTwin(), extra: 1 })
    refuses(withRow('roots', 0, { colour: 'red' }))
    refuses(withRow('bodies', 0, { secret: 'x' }))
    refuses(
      withRow('bodies', 0, {
        mesh: { mesh_id: MESH, key: 'k', status: 'ready', triangles: 1, url: 'x' }
      })
    )
    refuses(withRow('joints', 0, { limit: 1 }))
    refuses(withRow('bindings', 0, { unit: 'deg' }))
    refuses(withRow('links', 0, { why: 'x' }))
    refuses(Object.fromEntries(Object.entries(wireTwin()).filter(([key]) => key !== 'cut')))
    refuses(null)
    refuses([])
  })

  it('refuses an unknown word and takes every reason, unreadable included', () => {
    refuses(withRow('bodies', 1, { reason: 'source_disconnected' }))
    refuses(withRow('roots', 0, { kind: 'robot' }))
    refuses(withRow('joints', 0, { kind: 'spherical' }))
    refuses(withRow('bindings', 0, { zero_state: 'guessed' }))
    refuses(withRow('links', 0, { reason: 'source_disconnected' }))
    for (const reason of [
      'no_stored_geometry',
      'too_large',
      'too_detailed',
      'unreadable',
      'preparing',
      'connection_revoked',
      'no_geometry_here',
      'over_twin_cap',
      'not_in_workspace',
      'no_size'
    ]) {
      expect(decodeTwin(withRow('bodies', 1, { reason })).bodies[1].reason).toBe(reason)
    }
  })
})

describe('the bounds and references of a twin', () => {
  it('refuses a list past its bound: 129 bodies, 9 roots, 65 bindings', () => {
    const body = list(wireTwin(), 'bodies')[0]
    const bodies = (count: number): Wire[] =>
      Array.from({ length: count }, (_, n) => ({ ...body, cad_node_id: uuid(1000 + n) }))

    expect(
      decodeTwin({ ...wireTwin(), bodies: bodies(128), joints: [], bindings: [] }).bodies
    ).toHaveLength(128)
    refuses({ ...wireTwin(), bodies: bodies(129), joints: [], bindings: [] })
    const root = list(wireTwin(), 'roots')[0]
    const roots = Array.from({ length: 9 }, (_, n) => ({
      ...root,
      id: n === 0 ? ROOT : uuid(2000 + n)
    }))
    refuses({ ...wireTwin(), roots })
    const binding = list(wireTwin(), 'bindings')[0]
    refuses({ ...wireTwin(), bindings: Array.from({ length: 65 }, () => binding) })
  })

  it('refuses a matrix of 15 or 17 floats, a box of 2, a non-finite number', () => {
    refuses(withRow('bodies', 0, { matrix: IDENTITY.slice(0, 15) }))
    refuses(withRow('bodies', 0, { matrix: [...IDENTITY, 0] }))
    refuses(withRow('bodies', 0, { matrix: [Number.NaN, ...IDENTITY.slice(1)] }))
    refuses(withRow('bodies', 0, { bbox_min_m: [0, 0] }))
    refuses(withRow('joints', 0, { axis: [0, 0, Number.POSITIVE_INFINITY] }))
    refuses(withRow('bindings', 0, { zero: Number.NaN }))
  })

  it('refuses a name past 160 characters and a key past 2,048, and takes an empty name', () => {
    refuses(withRow('bodies', 0, { name: 'x'.repeat(161) }))
    expect(decodeTwin(withRow('bodies', 0, { name: 'x'.repeat(160) })).bodies[0].name).toHaveLength(
      160
    )
    expect(decodeTwin(withRow('bodies', 0, { name: '' })).bodies[0].name).toBe('')
    refuses(
      withRow('bodies', 0, {
        mesh: { mesh_id: MESH, key: 'k'.repeat(2049), status: 'ready', triangles: 1 }
      })
    )
    refuses(
      withRow('bodies', 0, { mesh: { mesh_id: MESH, key: '', status: 'ready', triangles: 1 } })
    )
    refuses(
      withRow('bodies', 0, {
        mesh: { mesh_id: MESH, key: 'k', status: 'ready', triangles: 50_001 }
      })
    )
  })
})

describe('the references and rules of a twin', () => {
  it('refuses a reference that names no row', () => {
    refuses(withRow('bodies', 1, { parent_body: uuid(99) }))
    refuses(withRow('bodies', 1, { group_id: uuid(99) }))
    refuses(withRow('bodies', 1, { joint_id: uuid(99) }))
    refuses(withRow('bodies', 1, { root_id: uuid(99) }))
    refuses(withRow('joints', 0, { child_body: uuid(99) }))
    refuses(withRow('joints', 0, { parent_body: uuid(99) }))
    refuses(withRow('bodies', 1, { cad_node_id: BASE_BODY }))
  })

  it("refuses a scene_model root without its id, and another kind's root with one", () => {
    refuses(withRow('roots', 0, { kind: 'scene_model' }))
    refuses(withRow('roots', 0, { scene_model_id: uuid(50) }))
    const scene = {
      roots: [
        { id: ROOT, name: 'rover', kind: 'scene_model', robot_id: ROOT, scene_model_id: uuid(50) }
      ]
    }
    const twin = decodeTwin({ ...wireTwin(), ...scene, bodies: [], joints: [], bindings: [] })
    expect(twin.roots[0]).toMatchObject({
      kind: 'scene_model',
      robotId: ROOT,
      sceneModelId: uuid(50)
    })
  })

  it("reads a binding's direction, 1 or -1 only, and refuses one without it", () => {
    expect(decodeTwin(withRow('bindings', 0, { direction: -1 })).bindings[0].direction).toBe(-1)
    const noDirection = Object.entries(list(wireTwin(), 'bindings')[0]).filter(
      ([key]) => key !== 'direction'
    )
    refuses({ ...wireTwin(), bindings: [Object.fromEntries(noDirection)] })
    for (const direction of [0, 2, '1', true, 1.5, null]) {
      refuses(withRow('bindings', 0, { direction }))
    }
  })

  it('holds a binding and a link to their reason rules', () => {
    refuses(withRow('bindings', 0, { status: 'not_moved', reason: null }))
    refuses(withRow('bindings', 0, { status: 'bound', reason: 'two_joints' }))
    expect(
      decodeTwin(
        withRow('bindings', 0, { zero_state: 'out_of_range', reason: 'zero_out_of_range' })
      ).bindings[0].reason
    ).toBe('zero_out_of_range')
    expect(
      decodeTwin(
        withRow('bindings', 0, {
          status: 'not_moved',
          reason: 'no_position_channel',
          channel: null
        })
      ).bindings[0].status
    ).toBe('not_moved')
    refuses(withRow('links', 0, { reason: null }))
    refuses(withRow('links', 0, { state: 'live' }))
    expect(
      decodeTwin(withRow('links', 0, { state: 'live', reason: null, broken_at: null })).links[0]
        .state
    ).toBe('live')
  })
})

describe('decodeTwinMesh', () => {
  const triangle = [0, 0, 0, 1, 0, 0, 0, 1, 0]

  it('reads the mesh JSON of an element, its key among them', () => {
    const mesh = decodeTwinMesh(
      { 'M0/base': { vertices: triangle }, 'M0/arm': { vertices: triangle } },
      'M0/base'
    )

    expect(mesh['M0/base'].vertices).toEqual(triangle)
    expect(Object.keys(mesh)).toEqual(['M0/base', 'M0/arm'])
  })

  it('refuses NaN, a vertex count not a multiple of 9, and a missing key', () => {
    expect(() =>
      decodeTwinMesh({ k: { vertices: [Number.NaN, ...triangle.slice(1)] } }, 'k')
    ).toThrow(/Invalid twin mesh/)
    expect(() => decodeTwinMesh({ k: { vertices: triangle.slice(0, 8) } }, 'k')).toThrow(
      /Invalid twin mesh/
    )
    expect(() => decodeTwinMesh({ k: { vertices: [] } }, 'k')).toThrow(/Invalid twin mesh/)
    expect(() => decodeTwinMesh({ other: { vertices: triangle } }, 'k')).toThrow(
      /Invalid twin mesh/
    )
    expect(() => decodeTwinMesh({ k: { vertices: triangle, normals: [] } }, 'k')).toThrow(
      /Invalid twin mesh/
    )
    expect(() => decodeTwinMesh([triangle], 'k')).toThrow(/Invalid twin mesh/)
  })

  it('takes 50,000 triangles and refuses 50,001, across the keys', () => {
    const vertices = (triangles: number): number[] => new Array<number>(triangles * 9).fill(0.5)

    expect(decodeTwinMesh({ k: { vertices: vertices(50_000) } }, 'k').k.vertices).toHaveLength(
      450_000
    )
    expect(() => decodeTwinMesh({ k: { vertices: vertices(50_001) } }, 'k')).toThrow(
      /Invalid twin mesh/
    )
    expect(() =>
      decodeTwinMesh({ a: { vertices: vertices(25_000) }, b: { vertices: vertices(25_001) } }, 'a')
    ).toThrow(/Invalid twin mesh/)
  })
})

describe('the twin reads and writes', () => {
  it('reads the twin with root and part repeated and encoded', async () => {
    const client = fakeClient(wireTwin())

    const twin = await getTwin('p 1', [ROOT, 'a/b'], [PART], client)

    expect(client.request).toHaveBeenCalledWith(
      `/projects/p%201/bench/twin?root=${ROOT}&root=a%2Fb&part=${PART}`
    )
    expect(twin.bodies).toHaveLength(2)
  })

  it('sends no query when there is nothing to ask for, and refuses an unreadable answer', async () => {
    const client = fakeClient({ ...wireTwin(), extra: 1 })

    await expect(getTwin('p', [], [], client)).rejects.toThrow(/Invalid twin/)
    expect(client.request).toHaveBeenCalledWith('/projects/p/bench/twin')
  })

  it('requests meshes with a POST of the node ids and reads the counts', async () => {
    const client = fakeClient({ queued: 2, ready: 1, refused: 0 })

    const result = await requestTwinMeshes('p', [ARM, BASE_BODY], client)

    expect(client.request).toHaveBeenCalledWith('/projects/p/bench/twin/meshes', {
      method: 'POST',
      body: { cad_node_ids: [ARM, BASE_BODY] }
    })
    expect(result).toEqual({ queued: 2, ready: 1, refused: 0 })
    await expect(
      requestTwinMeshes('p', [ARM], fakeClient({ queued: -1, ready: 0, refused: 0 }))
    ).rejects.toThrow(/Invalid twin/)
    await expect(
      requestTwinMeshes('p', [ARM], fakeClient({ queued: 1, ready: 0, refused: 0, more: 1 }))
    ).rejects.toThrow(/Invalid twin/)
  })

  it("passes a refusal's code on", async () => {
    const client: ApiClient = {
      request: vi.fn(async () => {
        throw new ApiError(429, 'twin_mesh_team_busy', 'busy')
      }),
      requestPage: vi.fn()
    }

    await expect(requestTwinMeshes('p', [ARM], client)).rejects.toMatchObject({
      status: 429,
      code: 'twin_mesh_team_busy'
    })
  })
})

describe('the CAD nodes and the run pin', () => {
  it('reads the CAD nodes with q only when there is a query', async () => {
    const rows = {
      nodes: [{ id: ROOT, name: 'Arm assembly', kind: 'assembly', source_name: 'Rover CAD' }],
      more: false
    }
    const client = fakeClient(rows)

    const nodes = await getCadNodes('p', 'arm 50%', client)
    await getCadNodes('p', '', client)

    expect(client.request).toHaveBeenNthCalledWith(1, '/projects/p/bench/cad-nodes?q=arm+50%25')
    expect(client.request).toHaveBeenNthCalledWith(2, '/projects/p/bench/cad-nodes')
    expect(nodes).toEqual({
      nodes: [{ id: ROOT, name: 'Arm assembly', kind: 'assembly', sourceName: 'Rover CAD' }],
      more: false
    })
  })

  it('cuts a query to the 120 characters the server takes', async () => {
    const client = fakeClient({ nodes: [], more: false })

    await getCadNodes('p', 'a'.repeat(130), client)

    expect(client.request).toHaveBeenCalledWith(`/projects/p/bench/cad-nodes?q=${'a'.repeat(120)}`)
  })

  it('refuses a CAD row of an unknown kind and a 65th row', async () => {
    const row = { id: ROOT, name: 'x', kind: 'drawing', source_name: 's' }
    await expect(getCadNodes('p', '', fakeClient({ nodes: [row], more: false }))).rejects.toThrow(
      /Invalid twin/
    )
    const part = { ...row, kind: 'part' }
    const many = Array.from({ length: 65 }, () => part)
    await expect(getCadNodes('p', '', fakeClient({ nodes: many, more: true }))).rejects.toThrow(
      /Invalid twin/
    )
  })

  it("pins a run's twin with a PUT of its roots and parts", async () => {
    const client = fakeClient({ ...wireTwin(), pinned: true })

    const twin = await putRunTwin('p', 'r/1', [ROOT], [PART], client)

    expect(client.request).toHaveBeenCalledWith('/projects/p/bench/runs/r%2F1/twin', {
      method: 'PUT',
      body: { roots: [ROOT], parts: [PART] }
    })
    expect(twin.pinned).toBe(true)
  })

  it("reads a run's pin, null on 404 and the error passed on otherwise", async () => {
    const client = fakeClient({ ...wireTwin(), pinned: true })
    expect((await getRunTwin('p', 'r1', client))?.pinned).toBe(true)
    expect(client.request).toHaveBeenCalledWith('/projects/p/bench/runs/r1/twin')

    const missing: ApiClient = {
      request: vi.fn(async () => {
        throw new ApiError(404, 'not_found', 'Not found')
      }),
      requestPage: vi.fn()
    }
    expect(await getRunTwin('p', 'r1', missing)).toBeNull()

    const refused: ApiClient = {
      request: vi.fn(async () => {
        throw new ApiError(403, 'forbidden', 'No')
      }),
      requestPage: vi.fn()
    }
    await expect(getRunTwin('p', 'r1', refused)).rejects.toMatchObject({ code: 'forbidden' })
  })
})

describe('fetchTwinMesh', () => {
  const body = JSON.stringify({ 'M0/base': { vertices: [0, 0, 0, 1, 0, 0, 0, 1, 0] } })
  const okFetch = (text = body): ReturnType<typeof vi.fn> =>
    vi.fn(async () => new Response(text, { status: 200 }))

  it('reads the mesh bytes for a node with the bearer and no caching', async () => {
    const fetchImpl = okFetch()

    const mesh = await fetchTwinMesh('p 1', MESH, ARM, null, {
      fetchImpl,
      baseUrl: BASE,
      getToken: async () => 'tok'
    })

    expect(fetchImpl).toHaveBeenCalledTimes(1)
    expect(fetchImpl.mock.calls[0][0]).toBe(
      `${BASE}/projects/p%201/bench/twin/meshes/${MESH}?node=${ARM}`
    )
    expect(fetchImpl.mock.calls[0][1]).toMatchObject({
      headers: { Authorization: 'Bearer tok' },
      cache: 'no-store'
    })
    expect(mesh['M0/base'].vertices).toHaveLength(9)
  })

  it('sends run only for a pinned twin, and no bearer without a token', async () => {
    const fetchImpl = okFetch()

    await fetchTwinMesh('p', MESH, ARM, 'r1', {
      fetchImpl,
      baseUrl: BASE,
      getToken: async () => null
    })

    expect(fetchImpl.mock.calls[0][0]).toBe(
      `${BASE}/projects/p/bench/twin/meshes/${MESH}?node=${ARM}&run=r1`
    )
    expect(fetchImpl.mock.calls[0][1]).toMatchObject({ headers: {}, cache: 'no-store' })
  })

  it('rejects with the error body’s code', async () => {
    const fetchImpl = vi.fn(
      async () =>
        new Response(JSON.stringify({ error: { code: 'not_found', message: 'Not found' } }), {
          status: 404
        })
    )

    await expect(
      fetchTwinMesh('p', MESH, ARM, null, { fetchImpl, baseUrl: BASE, getToken: async () => null })
    ).rejects.toMatchObject({ status: 404, code: 'not_found' })
  })

  it('refuses bytes that are not a mesh', async () => {
    const transport = { baseUrl: BASE, getToken: async () => null }

    await expect(
      fetchTwinMesh('p', MESH, ARM, null, { ...transport, fetchImpl: okFetch('not json') })
    ).rejects.toThrow(/Invalid twin mesh/)
    await expect(
      fetchTwinMesh('p', MESH, ARM, null, {
        ...transport,
        fetchImpl: okFetch('{"k":{"vertices":[1]}}')
      })
    ).rejects.toThrow(/Invalid twin mesh/)
  })
})

describe('TWIN_UNIT_FACTOR', () => {
  it('holds exactly the five units a joint places with', () => {
    expect(TWIN_UNIT_FACTOR).toEqual({
      revolute: { deg: Math.PI / 180, rad: 1 },
      prismatic: { m: 1, mm: 0.001, cm: 0.01 }
    })
    expect(Object.keys(TWIN_UNIT_FACTOR.revolute)).toHaveLength(2)
    expect(Object.keys(TWIN_UNIT_FACTOR.prismatic)).toHaveLength(3)
  })
})
