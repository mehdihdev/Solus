import { describe, expect, it } from 'vitest'
import type { HardwareConfig } from '../../../lib/api/hardware'
import { calibrationOf } from './useRobotSidebar'

const config = (calibration: unknown, by = 'user'): HardwareConfig =>
  ({
    schema_version: 1,
    robot_entity_id: 'r1',
    parts: { arm: { lifecycle: 'planned', calibration } },
    provenance: { 'parts.arm.calibration.values.range_min': { by } }
  }) as HardwareConfig

describe('calibrationOf', () => {
  it('counts a part whose calibration has numeric range_min and range_max', () => {
    expect(calibrationOf(config({ values: { range_min: 0, range_max: 4095 } }))).toEqual(['user'])
  })

  it.each([
    ['the repo layer’s empty calibration', { owner: 'repo' }],
    ['empty values', { values: {} }],
    ['only one end', { values: { range_min: 0 } }],
    ['a non-numeric end', { values: { range_min: '0', range_max: '4095' } }]
  ])('does not count %s', (_name, calibration) => {
    expect(calibrationOf(config(calibration))).toBeNull()
  })

  it('does not count a part without a calibration', () => {
    expect(
      calibrationOf({
        schema_version: 1,
        robot_entity_id: 'r1',
        parts: { a: { lifecycle: 'planned' } }
      } as HardwareConfig)
    ).toBeNull()
  })
})
