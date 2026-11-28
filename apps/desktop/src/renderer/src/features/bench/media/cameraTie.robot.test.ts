// SOLUSDEV-330 P10 (M2): a camera part is its robot's (streamed by a robot computer) only by its
// primary binding: `device_keys[0]` names a topic or a device path and no key is this computer's
// `uvc:` binding. A local camera that later gains a `ros2` alias (an import, `bench.map_channel`)
// stays this computer's camera.
import { describe, expect, it } from 'vitest'
import { partBinding, robotStreamedCamera } from './cameraTie'

describe('robotStreamedCamera decides from the primary key', () => {
  it('a robot camera keyed by its topic is its robot’s', () => {
    expect(robotStreamedCamera({ device_keys: ['/cam/image/compressed'] })).toBe(true)
    expect(robotStreamedCamera({ device_keys: ['/dev/video0', '/cam/image'] })).toBe(true)
  })

  it('an untied local camera that later gained a topic alias stays this computer’s', () => {
    const view = { device_keys: ['usb:CAM-0001', '/cam/image/compressed'] }
    expect(partBinding(view)).toEqual({ kind: 'none' })
    expect(robotStreamedCamera(view)).toBe(false)
  })

  it('a part with no keys or a uvc: binding anywhere is never its robot’s', () => {
    expect(robotStreamedCamera({ device_keys: [] })).toBe(false)
    expect(robotStreamedCamera({ device_keys: ['/cam/image', 'uvc:port-1-2'] })).toBe(false)
  })
})
