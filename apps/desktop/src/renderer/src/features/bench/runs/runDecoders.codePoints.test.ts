// SOLUSDEV-330 P2 fixes (entry 215, its runs part): a run decoder that caps a string counts code
// points, as the server counts them, so a name of 120 emoji (240 UTF-16 units) is a valid name.
import { describe, expect, it } from 'vitest'
import { decodeRunDetail, decodeRunSummary } from './runDecoders'

const ID = '11111111-1111-4111-8111-111111111111'
const AT = '2026-01-01T00:00:00Z'
const summary = (name: string): Record<string, unknown> => ({
  id: ID,
  robot_id: ID,
  session_id: null,
  name,
  origin: 'live',
  status: 'completed',
  started_at: AT,
  ended_at: AT,
  packet_count: 1,
  drop_count: 0,
  artifact_id: null
})
const ROBOT = '\u{1F916}'

describe('run decoders count code points', () => {
  it('reads a run name of 120 emoji, and refuses 121', () => {
    expect(decodeRunSummary(summary(ROBOT.repeat(120))).name).toBe(ROBOT.repeat(120))
    expect(() => decodeRunSummary(summary(ROBOT.repeat(121)))).toThrow()
    expect(() => decodeRunSummary(summary('x'.repeat(121)))).toThrow()
    expect(() => decodeRunSummary(summary(''))).toThrow()
  })

  it('reads a part name of 512 emoji in a manifest', () => {
    const manifest = {
      schema_version: 1,
      robot_id: ID,
      started_at: AT,
      packets: [],
      sensors: [],
      parts: [{ entity_id: ID, name: ROBOT.repeat(512), device_id: 'servo' }],
      snapshots: []
    }
    const detail = decodeRunDetail({ summary: summary('run'), manifest })
    expect(detail.manifest.parts[0].name).toBe(ROBOT.repeat(512))
  })
})
