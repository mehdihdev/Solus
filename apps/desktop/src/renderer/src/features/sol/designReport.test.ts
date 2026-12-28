import { describe, expect, it } from 'vitest'
import { parseReportFrame, streamDesignReport, type ReportEvent } from './designReport'
import { isReport, offersReport } from './slashCommand'

const CARD = {
  artifact_id: 'a1',
  uri: '/x',
  media_type: 'application/pdf',
  title: 'bme280 design report',
  source_tool: 'design_report',
  summary: 'PDF, 8 sheets.'
}
const frame = (event: string, data: unknown): string =>
  `event: ${event}\ndata: ${JSON.stringify(data)}\n\n`

function answering(chunks: string[], status = 200): { fetch: typeof fetch; calls: RequestInit[] } {
  const calls: RequestInit[] = []
  const body = new ReadableStream({
    start(controller) {
      chunks.forEach((chunk) => controller.enqueue(new TextEncoder().encode(chunk)))
      controller.close()
    }
  })
  const fetch = (async (_url: string, init: RequestInit) => {
    calls.push(init)
    return new Response(body, { status })
  }) as typeof globalThis.fetch
  return { fetch, calls }
}

describe('the /report command', () => {
  it.each(['/', '/r', '/REP', '/report', '/report '])('is offered for %j', (text) =>
    expect(offersReport(text)).toBe(true)
  )
  it.each(['', 'report', 'see /report', '/reports', '/x'])('is not offered for %j', (text) =>
    expect(offersReport(text)).toBe(false)
  )
  it('counts as the command with words after it, and only at the start', () => {
    expect(['/report', ' /Report please', '/report\nnow'].every(isReport)).toBe(true)
    expect(['/reports', 'make a /report', '/rep'].some(isReport)).toBe(false)
  })
})

describe('streamDesignReport', () => {
  it('reads each event across chunk edges, with the bearer and only the fields it has', async () => {
    const text =
      frame('progress', { step: 1, steps: 8, label: 'Reading the schematic' }) +
      frame('report', CARD)
    const { fetch, calls } = answering([text.slice(0, 40), text.slice(40, 90), text.slice(90)])
    const events: ReportEvent[] = []
    await streamDesignReport({
      projectId: 'p1',
      conversationId: 'c1',
      onEvent: (event) => events.push(event),
      fetchImpl: fetch,
      getToken: async () => 'tok'
    })
    expect(events.map((e) => e.type)).toEqual(['progress', 'report'])
    expect(events[1]).toMatchObject({ artifact: { artifactId: 'a1', title: CARD.title } })
    expect(calls[0].body).toBe('{"conversation_id":"c1"}')
    expect(calls[0].headers).toMatchObject({ Authorization: 'Bearer tok' })
  })

  it("rejects a refusal with the server's own words", async () => {
    const refusal = { error: { code: 'companion_offline', message: 'Open the folder.' } }
    const { fetch } = answering([JSON.stringify(refusal)], 409)
    await expect(
      streamDesignReport({
        projectId: 'p1',
        conversationId: null,
        projectPath: 'a.kicad_pro',
        onEvent: () => undefined,
        fetchImpl: fetch,
        getToken: async () => null
      })
    ).rejects.toMatchObject({ code: 'companion_offline', message: 'Open the folder.' })
  })

  it.each([
    'data: {}',
    'event: progress\ndata: nonsense',
    'event: progress\ndata: {"step":"1","steps":8,"label":"x"}',
    'event: constructor\ndata: {}',
    'event: report\ndata: {"uri":"/x"}',
    'event: error\ndata: null'
  ])('drops the malformed frame %j', (block) => expect(parseReportFrame(block)).toBeNull())

  it('keeps only designs that can be named', () => {
    const designs = [{ name: 'a', relative_path: 'a/a.kicad_pro', open_in_kicad: true }, null, {}]
    expect(parseReportFrame(frame('designs', { designs }).trim())).toEqual({
      type: 'designs',
      designs: [{ name: 'a', path: 'a/a.kicad_pro', openInKicad: true }]
    })
  })
})
