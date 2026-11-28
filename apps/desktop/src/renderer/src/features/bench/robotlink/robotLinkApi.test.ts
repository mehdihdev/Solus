// SOLUSDEV-330 P10-22: the robot recording routes R1 to R4 (spec 1.13) through the typed client:
// the bearer, the method, the path, the strict answer, and each refusal as the envelope's error.
import { describe, expect, it } from 'vitest'
import { createApiClient, type ApiClient } from '../../../lib/api/client'
import { ApiError } from '../../../lib/api/envelope.types'
import {
  cancelRobotPull,
  deleteRobotRecording,
  listRobotRecordings,
  pullRobotRecording
} from './robotLinkApi'

const uuid = (n: number): string => `00000000-0000-4000-8000-${String(n).padStart(12, '0')}`
const PROJECT = uuid(1)
const SESSION = uuid(2)
const RUN = uuid(3)
const BASE = 'http://api.test/api/v1'

interface Sent {
  url: string
  method: string
  auth: string | null
  body: unknown
}

/** A typed client over a fetch that answers `status` and `body` and records what was sent. */
function clientAnswering(status: number, body: unknown): { client: ApiClient; sent: Sent[] } {
  const sent: Sent[] = []
  const fetchImpl = async (url: RequestInfo | URL, init?: RequestInit): Promise<Response> => {
    const headers = new Headers(init?.headers)
    sent.push({
      url: String(url),
      method: init?.method ?? 'GET',
      auth: headers.get('Authorization'),
      body: init?.body
    })
    return new Response(JSON.stringify(body), { status })
  }
  return { client: createApiClient({ baseUrl: BASE, getToken: () => 'token-1', fetchImpl }), sent }
}

const refusal = (code: string): unknown => ({ error: { code, message: `refused: ${code}` } })

const RECORDINGS = {
  recordings: [
    {
      brain_id: uuid(5),
      run_id: RUN,
      started_at: '2026-11-22T09:00:00Z',
      bytes: 340_000_000,
      segments: 12,
      complete: true,
      state: 'left'
    }
  ],
  others: 1,
  others_bytes: 5_000_000
}

describe('listRobotRecordings (R1)', () => {
  it('GETs the session’s robot recordings with the bearer and decodes them', async () => {
    const { client, sent } = clientAnswering(200, { data: RECORDINGS })

    await expect(listRobotRecordings(PROJECT, SESSION, client)).resolves.toEqual(RECORDINGS)
    expect(sent).toEqual([
      {
        url: `${BASE}/projects/${PROJECT}/bench/sessions/${SESSION}/robot-recordings`,
        method: 'GET',
        auth: 'Bearer token-1',
        body: undefined
      }
    ])
  })

  it('refuses an answer past its bound', async () => {
    const bad = { ...RECORDINGS, others: -1 }
    const { client } = clientAnswering(200, { data: bad })

    await expect(listRobotRecordings(PROJECT, SESSION, client)).rejects.toThrow(/could not read/)
  })

  it.each([
    [404, 'not_found'],
    [409, 'no_robot_link'],
    [503, 'source_unavailable']
  ])('rejects a %s with the envelope’s error', async (status, code) => {
    const { client } = clientAnswering(status, refusal(code))

    await expect(listRobotRecordings(PROJECT, SESSION, client)).rejects.toMatchObject({
      name: 'ApiError',
      status,
      code
    })
  })

  it('escapes the ids it puts in the path', async () => {
    const { client, sent } = clientAnswering(200, { data: RECORDINGS })

    await listRobotRecordings('a/b', '../x', client)
    expect(sent[0].url).toBe(`${BASE}/projects/a%2Fb/bench/sessions/..%2Fx/robot-recordings`)
  })
})

describe('pullRobotRecording (R2)', () => {
  it('POSTs with no body and answers the state', async () => {
    const { client, sent } = clientAnswering(202, { data: { state: 'waiting' } })

    await expect(pullRobotRecording(PROJECT, RUN, client)).resolves.toBe('waiting')
    expect(sent).toEqual([
      {
        url: `${BASE}/projects/${PROJECT}/bench/runs/${RUN}/robot-recording/pull`,
        method: 'POST',
        auth: 'Bearer token-1',
        body: undefined
      }
    ])
  })

  it.each([
    [409, 'no_robot_recording'],
    [409, 'pull_in_flight'],
    [429, 'rate_limited'],
    [503, 'streamer_missing']
  ])('rejects a %s %s with the envelope’s error', async (status, code) => {
    const { client } = clientAnswering(status, refusal(code))

    const failure = pullRobotRecording(PROJECT, RUN, client)

    await expect(failure).rejects.toBeInstanceOf(ApiError)
    await expect(failure).rejects.toMatchObject({ status, code, message: `refused: ${code}` })
  })

  it('refuses an unknown state', async () => {
    const { client } = clientAnswering(202, { data: { state: 'queued' } })

    await expect(pullRobotRecording(PROJECT, RUN, client)).rejects.toThrow(/could not read/)
  })
})

describe('cancelRobotPull (R3)', () => {
  it('POSTs the cancel and answers the state', async () => {
    const { client, sent } = clientAnswering(200, { data: { state: 'cancelled' } })

    await expect(cancelRobotPull(PROJECT, RUN, client)).resolves.toBe('cancelled')
    expect(sent[0]).toMatchObject({
      url: `${BASE}/projects/${PROJECT}/bench/runs/${RUN}/robot-recording/cancel`,
      method: 'POST',
      auth: 'Bearer token-1'
    })
  })

  it('rejects a 409 not_pulling with the envelope’s error', async () => {
    const { client } = clientAnswering(409, refusal('not_pulling'))

    await expect(cancelRobotPull(PROJECT, RUN, client)).rejects.toMatchObject({
      status: 409,
      code: 'not_pulling'
    })
  })
})

describe('deleteRobotRecording (R4)', () => {
  it('DELETEs the robot copy and answers the segments removed', async () => {
    const { client, sent } = clientAnswering(200, { data: { removed: 12 } })

    await expect(deleteRobotRecording(PROJECT, RUN, client)).resolves.toBe(12)
    expect(sent[0]).toMatchObject({
      url: `${BASE}/projects/${PROJECT}/bench/runs/${RUN}/robot-recording`,
      method: 'DELETE',
      auth: 'Bearer token-1'
    })
  })

  it('rejects a 409 pull_in_flight and a 404 with the envelope’s error', async () => {
    for (const [status, code] of [
      [409, 'pull_in_flight'],
      [404, 'not_found']
    ] as const) {
      const { client } = clientAnswering(status, refusal(code))
      await expect(deleteRobotRecording(PROJECT, RUN, client)).rejects.toMatchObject({
        status,
        code
      })
    }
  })

  it('refuses a removed count that is not a count', async () => {
    const { client } = clientAnswering(200, { data: { removed: 'all' } })

    await expect(deleteRobotRecording(PROJECT, RUN, client)).rejects.toThrow(/could not read/)
  })
})
