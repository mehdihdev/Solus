// SOLUSDEV-330 P2-10: a session's checks read (bench-sessions.md §8), decoded strictly.
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { api } from '../../../lib/api/client'
import {
  decodeSessionChecks,
  fetchSessionChecks,
  type PartCheck,
  type SessionChecks
} from './benchChecksApi'

vi.mock('../../../lib/api/client', () => ({ api: { request: vi.fn() } }))

const uuid = (n: number): string => `00000000-0000-4000-8000-${String(n).padStart(12, '0')}`
const repeat = <T>(item: T, count: number): T[] => Array.from({ length: count }, () => item)

const reference = {
  channel: null,
  quantity: 'position',
  slot: 'limit',
  source: 'config',
  judged: true
} as const
const unmet = {
  rule_id: 'rate_drift',
  kind: 'fact',
  name: 'expected rate',
  set_in: 'the part config',
  text: 'no expected rate is set for this part'
} as const
const part = (n: number, extra: Partial<PartCheck> = {}): PartCheck => ({
  part_id: uuid(n),
  root_id: uuid(1),
  channels: [
    { name: 'elbow.position', unit: 'deg' },
    { name: 'elbow.load_ratio', unit: null }
  ],
  references: [
    reference,
    { channel: 'elbow.load_ratio', quantity: null, slot: 'rate', source: 'measured', judged: false }
  ],
  unmet: [unmet],
  dropped: { off_unit: ['elbow.voltage'], future: [] },
  rules_skipped: 0,
  truncated: false,
  ...extra
})
const checks = (extra: Partial<SessionChecks> = {}): SessionChecks => ({
  session_id: uuid(30),
  parts: [part(11)],
  assessed_at: '2026-11-18T10:00:01.250000Z',
  truncated: false,
  ...extra
})
const refuses = (value: unknown): void => {
  expect(() => decodeSessionChecks(value)).toThrow(/Invalid session checks/)
}

beforeEach(() => vi.clearAllMocks())

describe('decodeSessionChecks', () => {
  it('decodes a body unchanged, also one before the first assessment', () => {
    const stated = checks({ parts: [part(11, { set_aside: 0 })] })
    expect(decodeSessionChecks(stated)).toEqual(stated)
    const before = checks({ parts: [], assessed_at: null })
    expect(decodeSessionChecks(before)).toEqual(before)
  })

  it('takes the caps of the wire and its truncated flags', () => {
    const full = checks({
      truncated: true,
      parts: Array.from({ length: 64 }, (_, n) =>
        part(100 + n, {
          truncated: true,
          channels: repeat({ name: 'a0', unit: null }, 64),
          references: repeat(reference, 128),
          unmet: repeat(unmet, 128),
          dropped: { off_unit: repeat('a0', 32), future: repeat('a1', 32) }
        })
      )
    })

    const decoded = decodeSessionChecks(full)

    expect(decoded.truncated).toBe(true)
    expect(decoded.parts).toHaveLength(64)
    expect(decoded.parts[0].truncated).toBe(true)
    expect(decoded.parts[0].references).toHaveLength(128)
    expect(decoded.parts[0].unmet).toHaveLength(128)
  })
})

describe('the judged flag and the length of a text', () => {
  it('reads whether a reference is judged, a reference with no judged key as not judged', () => {
    const unsaid = { channel: null, quantity: 'position', slot: 'limit', source: 'config' }
    const decoded = decodeSessionChecks(
      checks({ parts: [part(11, { references: [reference, unsaid as typeof reference] })] })
    )

    expect(decoded.parts[0].references.map((ref) => ref.judged)).toEqual([true, false])
    expect(decoded.parts[0].references[1]).toEqual({ ...reference, judged: false })
    refuses(
      checks({
        parts: [part(11, { references: [{ ...reference, judged: 'yes' as unknown as true }] })]
      })
    )
    refuses(
      checks({
        parts: [part(11, { references: [{ ...reference, judged: null as unknown as true }] })]
      })
    )
  })

  it('counts the length of a text in code points, as the server does', () => {
    const long = '\u{1F916}'.repeat(400)
    const decoded = decodeSessionChecks(
      checks({ parts: [part(11, { unmet: [{ ...unmet, text: long }] })] })
    )

    expect(decoded.parts[0].unmet[0].text).toBe(long)
    refuses(checks({ parts: [part(11, { unmet: [{ ...unmet, text: `${long}x` }] })] }))
  })
})

describe('the caps and the words of a checks read', () => {
  it('refuses a list past its cap', () => {
    refuses(checks({ parts: Array.from({ length: 65 }, (_, n) => part(100 + n)) }))
    refuses(checks({ parts: [part(11, { references: repeat(reference, 129) })] }))
    refuses(checks({ parts: [part(11, { unmet: repeat(unmet, 129) })] }))
    refuses(checks({ parts: [part(11, { channels: repeat({ name: 'a0', unit: null }, 65) })] }))
    refuses(checks({ parts: [part(11, { dropped: { off_unit: repeat('a0', 33), future: [] } })] }))
  })

  it('refuses an unknown key at every level', () => {
    refuses({ ...checks(), owner: 'x' })
    refuses(checks({ parts: [{ ...part(11), name: 'elbow' } as PartCheck] }))
    refuses(
      checks({ parts: [part(11, { unmet: [{ ...unmet, hint: 'x' } as PartCheck['unmet'][0]] })] })
    )
    refuses(
      checks({
        parts: [
          part(11, { dropped: { off_unit: [], future: [], late: [] } as PartCheck['dropped'] })
        ]
      })
    )
  })

  it('refuses a value outside its type', () => {
    refuses(null)
    refuses(checks({ session_id: 'not-an-id' }))
    refuses(checks({ assessed_at: 'a moment ago' }))
    refuses(checks({ parts: [part(11, { rules_skipped: -1 })] }))
    refuses(
      checks({
        parts: [part(11, { references: [{ ...reference, slot: 'ceiling' as 'limit' }] })]
      })
    )
    refuses(checks({ parts: [part(11, { unmet: [{ ...unmet, kind: 'guess' as 'fact' }] })] }))
  })
})

describe('the rules set aside for a part (P5b, decision 33)', () => {
  it('reads an absent set_aside as 0, as an older server sends it', () => {
    expect(decodeSessionChecks(checks()).parts[0].set_aside).toBe(0)
  })

  it('reads a present set_aside as its number', () => {
    const decoded = decodeSessionChecks(
      checks({ parts: [part(11, { set_aside: 11 }), part(12, { set_aside: 0 })] })
    )

    expect(decoded.parts.map((p) => p.set_aside)).toEqual([11, 0])
  })

  it('refuses a set_aside that is negative or not a whole number, as the other counts', () => {
    for (const bad of [-1, 1.5, '11', null, Number.NaN])
      refuses(checks({ parts: [part(11, { set_aside: bad as number })] }))
  })
})

describe('fetchSessionChecks', () => {
  it('reads one session through the typed client', async () => {
    vi.mocked(api.request).mockResolvedValue(checks())

    const read = await fetchSessionChecks('p 1', uuid(30))

    expect(api.request).toHaveBeenCalledTimes(1)
    expect(api.request).toHaveBeenCalledWith(`/projects/p%201/bench/sessions/${uuid(30)}/checks`)
    expect(read.parts[0].part_id).toBe(uuid(11))
  })

  it('throws on a response it cannot read safely, and passes a refusal on', async () => {
    vi.mocked(api.request).mockResolvedValue({ session_id: uuid(30) })
    await expect(fetchSessionChecks('p', uuid(30))).rejects.toThrow(/Invalid session checks/)

    vi.mocked(api.request).mockRejectedValue(new Error('gone'))
    await expect(fetchSessionChecks('p', uuid(30))).rejects.toThrow('gone')
  })
})
