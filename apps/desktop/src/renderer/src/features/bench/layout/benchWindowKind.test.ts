// SOLUSDEV-330 P2-09: the derived window kind (live-bench.md Appendix B, spec 1.9).
import { describe, expect, it } from 'vitest'
import { channelQuantity, deriveWindowKind } from './benchWindowKind'

const named = (...names: string[]): { name: string }[] => names.map((name) => ({ name }))

describe('channelQuantity', () => {
  it('takes the text after the last dot, lower-cased, without commanded_ and one axis suffix', () => {
    expect(channelQuantity('servo.Commanded_Position')).toBe('position')
    expect(channelQuantity('imu.accel_x')).toBe('accel')
    expect(channelQuantity('a.b.gyro_w')).toBe('gyro')
    expect(channelQuantity('pos_x_y')).toBe('pos_x')
    expect(channelQuantity('a0')).toBe('a0')
  })
})

describe('deriveWindowKind', () => {
  it('rule 1: a video display is a camera', () => {
    expect(deriveWindowKind([{ name: 'frame', display: 'video' }, { name: 'position' }])).toBe(
      'camera'
    )
  })

  it('rule 2: a scan or points display is a lidar', () => {
    expect(deriveWindowKind([{ name: 'ranges', display: 'scan' }])).toBe('lidar')
    expect(deriveWindowKind([{ name: 'cloud', display: 'points' }, { name: 'yaw' }])).toBe('lidar')
  })

  it('rule 3: an orientation display, an attitude quantity, or accel with gyro is an imu', () => {
    expect(deriveWindowKind([{ name: 'q', display: 'orientation' }])).toBe('imu')
    expect(deriveWindowKind(named('imu.yaw'))).toBe('imu')
    expect(deriveWindowKind(named('quat_w'))).toBe('imu')
    expect(deriveWindowKind(named('accel_x', 'accel_y', 'accel_z', 'gyro_x'))).toBe('imu')
  })

  it('rule 4: an angle display or a position quantity is an actuator', () => {
    expect(deriveWindowKind([{ name: 'theta', display: 'angle' }])).toBe('actuator')
    expect(
      deriveWindowKind(named('servo.position', 'servo.commanded_position', 'servo.current'))
    ).toBe('actuator')
  })

  it('rule 5: everything else is a scalar', () => {
    expect(deriveWindowKind(named('accel_x'))).toBe('scalar')
    expect(deriveWindowKind(named('a0', 'a1'))).toBe('scalar')
    expect(deriveWindowKind([])).toBe('scalar')
  })

  it('a channel with a plot display named category changes nothing', () => {
    expect(deriveWindowKind([{ name: 'category', display: 'plot' }])).toBe('scalar')
    expect(deriveWindowKind([{ name: 'category', display: 'plot' }, { name: 'position' }])).toBe(
      'actuator'
    )
  })

  it('a camera wins over every later rule, whatever the channel order', () => {
    expect(
      deriveWindowKind([{ name: 'position' }, { name: 'yaw' }, { name: 'img', display: 'video' }])
    ).toBe('camera')
  })

  it('a null display is no display', () => {
    expect(deriveWindowKind([{ name: 'v', display: null }])).toBe('scalar')
  })
})
