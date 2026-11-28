// SOLUSDEV-330 P3 fixes (entry 8, its server half): the server's part run fixture carries a
// since-boot board's clock row and its placed packets' `producer_at`, written by
// `T/test_bench_wire_fixtures.py` (never edited here). The run decoder takes the server's own
// RunClock keys, so a key the server renames or adds fails here.
import { readFileSync } from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { describe, expect, it } from 'vitest'
import { decodeRunDetail } from './runDecoders'

const FIXTURE = path.resolve(
  path.dirname(fileURLToPath(import.meta.url)),
  '../../../../../../../../packages/api/tests/fixtures/bench_wire/run_detail_part.json'
)
const wire = (): unknown => JSON.parse(readFileSync(FIXTURE, 'utf8'))

describe('the server part run fixture with a clock row', () => {
  it('decodes as written', () => {
    const value = wire()
    expect(decodeRunDetail(value)).toEqual(value)
  })

  it("keeps the board's clock row, field by field", () => {
    const { manifest } = decodeRunDetail(wire())
    expect(manifest.schema_version).toBe(3) // the server writes version 3 from P4
    expect(manifest.clocks).toHaveLength(1)
    const [row] = manifest.clocks ?? []
    expect(row).toEqual({
      source: 'usb:LONE-BOARD-0001',
      device_id: 'usb:LONE-BOARD-0001',
      basis: 'since_boot',
      stamped_by: 'device',
      method: 'arrival_min',
      offset_us: 1793778505082884,
      jitter_us: 800,
      modulus_us: 2 ** 32,
      wraps: 1,
      resets: 0,
      segments: [{ from_seq: 0, offset_us: 1793778505082704 }]
    })
  })

  it("keeps each placed packet's producer_at beside its placed time, across the wrap", () => {
    const { manifest } = decodeRunDetail(wire())
    const [first, second] = manifest.packets
    expect(first?.timestamp).toBe('2026-11-04T09:00:00Z')
    expect(first?.producer_at).toBe('1970-01-01T01:11:34.917296Z') // 50 ms before 2^32 µs
    expect(second?.timestamp).toBe('2026-11-04T09:00:00.100000Z')
    expect(second?.producer_at).toBe('1970-01-01T00:00:00.050000Z') // 50 ms past the wrap
  })
})
