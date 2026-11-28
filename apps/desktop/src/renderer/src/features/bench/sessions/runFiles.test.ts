// SOLUSDEV-330 P4-12: a run's two downloads (spec 1.14 `D/sessions/runFiles.ts`, V8;
// bench-runs.md "A run's files"). Built like `fetchArtifactBlob`: the bearer from the auth store,
// the path joined to the API base, an error body unwrapped into the envelope's `ApiError`.
import { describe, expect, it, vi } from 'vitest'
import { ApiError } from '../../../lib/api/envelope.types'
import { fetchRunFile, runFileName } from './runFiles'

const BASE = 'https://api.example.invalid/api/v1'

function okFetch(body = 'bytes'): ReturnType<typeof vi.fn> {
  return vi.fn(async () => new Response(body, { status: 200 }))
}

describe('fetchRunFile', () => {
  it('reads the recording from the run’s own recording route', async () => {
    const fetchImpl = okFetch('mcap')
    const blob = await fetchRunFile('p 1', 'run/1', 'recording', {
      fetchImpl,
      baseUrl: BASE,
      getToken: async () => null
    })

    expect(fetchImpl).toHaveBeenCalledTimes(1)
    expect(fetchImpl.mock.calls[0][0]).toBe(`${BASE}/projects/p%201/bench/runs/run%2F1/recording`)
    expect(await blob.text()).toBe('mcap')
  })

  it('reads the session file from the run’s manifest route', async () => {
    const fetchImpl = okFetch('{}')
    await fetchRunFile('p1', 'r1', 'manifest', {
      fetchImpl,
      baseUrl: BASE,
      getToken: async () => null
    })

    expect(fetchImpl.mock.calls[0][0]).toBe(`${BASE}/projects/p1/bench/runs/r1/manifest`)
  })

  it('sends the bearer token, and no header without one', async () => {
    const withToken = okFetch()
    await fetchRunFile('p1', 'r1', 'manifest', {
      fetchImpl: withToken,
      baseUrl: BASE,
      getToken: async () => 'tok'
    })
    const without = okFetch()
    await fetchRunFile('p1', 'r1', 'manifest', {
      fetchImpl: without,
      baseUrl: BASE,
      getToken: async () => null
    })

    expect(withToken.mock.calls[0][1]).toMatchObject({ headers: { Authorization: 'Bearer tok' } })
    expect(without.mock.calls[0][1]).toMatchObject({ headers: {} })
  })

  it('passes the abort signal through', async () => {
    const fetchImpl = okFetch()
    const controller = new AbortController()
    await fetchRunFile('p1', 'r1', 'recording', {
      fetchImpl,
      baseUrl: BASE,
      getToken: async () => null,
      signal: controller.signal
    })

    expect(fetchImpl.mock.calls[0][1]).toMatchObject({ signal: controller.signal })
  })

  it('unwraps an error body into the envelope’s error', async () => {
    const body = JSON.stringify({ error: { code: 'no_recording', message: 'No recording.' } })
    const fetchImpl = vi.fn(async () => new Response(body, { status: 404 }))
    const read = fetchRunFile('p1', 'r1', 'recording', {
      fetchImpl,
      baseUrl: BASE,
      getToken: async () => null
    })

    await expect(read).rejects.toBeInstanceOf(ApiError)
    await expect(read).rejects.toMatchObject({ status: 404, code: 'no_recording' })
  })

  it('refuses a body that is not JSON with the status alone', async () => {
    const fetchImpl = vi.fn(async () => new Response('<html>', { status: 502 }))
    const read = fetchRunFile('p1', 'r1', 'manifest', {
      fetchImpl,
      baseUrl: BASE,
      getToken: async () => null
    })

    await expect(read).rejects.toMatchObject({ status: 502, code: 'unknown_error' })
  })
})

describe('runFileName', () => {
  it('names the file as the server does: safe characters, cut to 80, else run', () => {
    expect(runFileName('pick and place', 'recording')).toBe('pick and place.mcap')
    expect(runFileName('arm/elbow: <b>', 'manifest')).toBe('arm_elbow_ _b_.bench-run.json')
    expect(runFileName('', 'recording')).toBe('run.mcap')
    expect(runFileName('x'.repeat(200), 'recording')).toBe(`${'x'.repeat(80)}.mcap`)
  })
})
