// SOLUSDEV-330 P5C-03: `window.solus.bench.cameras` — a thin invoke wrapper
// over `bench:cameras:here`. It sends only the bindings (a copy) and `fresh`,
// and never rejects: anything but an answer with a boolean `ok` reads
// unreadable.
import { describe, expect, it } from 'vitest'
import { createBenchCamerasBridge } from './benchCamerasBridge'
import { parseAsk } from '../main/media/cameraPorts'

const BCBT_UNREADABLE = { ok: false, reason: 'unreadable' }
const BCBT_ANSWER = { ok: true, cameras: [], unclaimed: 0 }

function bcbtBridge(
  answer: unknown,
  calls: unknown[][] = []
): ReturnType<typeof createBenchCamerasBridge> {
  return createBenchCamerasBridge({
    invoke: async (...args: unknown[]) => {
      calls.push(args)
      if (answer instanceof Error) throw answer
      return answer
    }
  })
}

describe('createBenchCamerasBridge', () => {
  it('asks the channel with a copy of the bindings', async () => {
    const calls: unknown[][] = []
    const bindings = ['SN1']
    expect(await bcbtBridge(BCBT_ANSWER, calls).here(bindings)).toEqual(BCBT_ANSWER)
    expect(calls).toEqual([['bench:cameras:here', { bindings: ['SN1'] }]])
    const sent = calls[0]?.[1] as { bindings: string[] }
    expect(sent.bindings).not.toBe(bindings)
    expect(parseAsk(sent)).toEqual({ bindings: ['SN1'] })
  })

  it('adds fresh only when asked fresh', async () => {
    const calls: unknown[][] = []
    const bridge = bcbtBridge(BCBT_ANSWER, calls)
    await bridge.here(['SN1'], true)
    await bridge.here(['SN1'], false)
    expect(calls).toEqual([
      ['bench:cameras:here', { bindings: ['SN1'], fresh: true }],
      ['bench:cameras:here', { bindings: ['SN1'] }]
    ])
    expect(parseAsk(calls[0]?.[1])).toEqual({ bindings: ['SN1'], fresh: true })
  })

  it.each([
    ['a rejected invoke', new Error('no handler')],
    ['null', null],
    ['an ok that is not a boolean', { ok: 'yes' }],
    ['an array', [true]]
  ])('reads %s as unreadable, never rejecting', async (_label, answer) => {
    await expect(bcbtBridge(answer).here(['SN1'])).resolves.toEqual(BCBT_UNREADABLE)
  })

  it('reads bindings that are not a list as unreadable, sending nothing', async () => {
    const calls: unknown[][] = []
    const here = bcbtBridge(BCBT_ANSWER, calls).here as (b: unknown) => Promise<unknown>
    await expect(here(null)).resolves.toEqual(BCBT_UNREADABLE)
    expect(calls).toEqual([])
  })
})
