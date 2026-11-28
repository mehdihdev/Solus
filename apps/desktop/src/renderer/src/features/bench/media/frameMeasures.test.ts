import { describe, expect, it } from 'vitest'
import type { PartViewChannel } from '../benchScreen.types'
import {
  FRAME_TAP_HZ,
  SIGNATURE_MASK,
  SIGNATURE_SIDE,
  THUMB_HEIGHT,
  THUMB_WIDTH,
  frameSignature,
  framesInLastSecond,
  lumaChange,
  meanLuma,
  measureNames,
  measurePacket,
  measureValues
} from './frameMeasures'

const PIXELS = THUMB_WIDTH * THUMB_HEIGHT

function image(fill: (pixel: number) => [number, number, number]): Uint8ClampedArray {
  const rgba = new Uint8ClampedArray(PIXELS * 4)
  for (let pixel = 0; pixel < PIXELS; pixel += 1) {
    const [r, g, b] = fill(pixel)
    rgba.set([r, g, b, 255], pixel * 4)
  }
  return rgba
}

const black = image(() => [0, 0, 0])
const white = image(() => [255, 255, 255])

function channel(name: string, declared = true): PartViewChannel {
  return { name, unit: null, display: 'plot', range: null, role: null, declared, live: false }
}

describe('the frame tap constants', () => {
  it('match the spec', () => {
    expect([FRAME_TAP_HZ, THUMB_WIDTH, THUMB_HEIGHT, SIGNATURE_SIDE]).toEqual([5, 64, 36, 64])
    expect(SIGNATURE_MASK).toBe(536_870_911)
  })
})

describe('meanLuma', () => {
  it('reads black as 0 and white as 100', () => {
    expect(meanLuma(black)).toBe(0)
    expect(meanLuma(white)).toBe(100)
  })

  it('reads a half-grey image as half, to two decimals', () => {
    expect(meanLuma(image(() => [128, 128, 128]))).toBe(50.2)
    expect(meanLuma(image((pixel) => (pixel % 2 === 0 ? [255, 255, 255] : [0, 0, 0])))).toBe(50)
  })

  it('weighs the channels as BT.601 does', () => {
    expect(meanLuma(image(() => [255, 0, 0]))).toBe(29.9)
    expect(meanLuma(image(() => [0, 255, 0]))).toBe(58.7)
    expect(meanLuma(image(() => [0, 0, 255]))).toBe(11.4)
  })

  it('reads an empty buffer as 0', () => {
    expect(meanLuma(new Uint8ClampedArray(0))).toBe(0)
  })
})

describe('lumaChange', () => {
  it('is null with no previous thumbnail', () => {
    expect(lumaChange(null, white)).toBeNull()
  })

  it('is 0 for two equal images and 100 from black to white', () => {
    expect(
      lumaChange(
        black,
        image(() => [0, 0, 0])
      )
    ).toBe(0)
    expect(lumaChange(black, white)).toBe(100)
    expect(lumaChange(white, black)).toBe(100)
  })

  it('is null for thumbnails of different sizes', () => {
    expect(lumaChange(black, new Uint8ClampedArray(8))).toBeNull()
  })
})

describe('frameSignature', () => {
  const luma = Uint8Array.from({ length: SIGNATURE_SIDE * SIGNATURE_SIDE }, (_, i) => (i * 7) % 256)

  it('is equal for equal bytes', () => {
    expect(frameSignature(luma)).toBe(frameSignature(Uint8Array.from(luma)))
  })

  it('differs for a one-byte change', () => {
    const changed = Uint8Array.from(luma)
    changed[2048] = (changed[2048] + 1) % 256
    expect(frameSignature(changed)).not.toBe(frameSignature(luma))
  })

  it('never passes 29 bits and is a non-negative integer', () => {
    for (let seed = 0; seed < 200; seed += 1) {
      const bytes = Uint8Array.from({ length: 64 }, (_, i) => (i * 31 + seed * 17) % 256)
      const signature = frameSignature(bytes)
      expect(Number.isInteger(signature)).toBe(true)
      expect(signature).toBeGreaterThanOrEqual(0)
      expect(signature).toBeLessThanOrEqual(536_870_911)
    }
  })

  it('is FNV-1a 32 masked to 29 bits', () => {
    // FNV-1a 32 of "a" is 0xe40c292c; masked: 0x040c292c
    expect(frameSignature(Uint8Array.from([0x61]))).toBe(0x040c292c)
    expect(frameSignature(new Uint8Array(0))).toBe(0x811c9dc5 & SIGNATURE_MASK)
  })
})

describe('framesInLastSecond', () => {
  it('counts the frames of the last second, the edge one second ago excluded', () => {
    const now = 10_000_000
    const stamps = [8_500_000, 9_000_000, 9_000_001, 9_500_000, 10_000_000]
    expect(framesInLastSecond(stamps, now)).toBe(3)
  })

  it('ignores frames stamped after now and reads none as 0', () => {
    expect(framesInLastSecond([10_000_001], 10_000_000)).toBe(0)
    expect(framesInLastSecond([], 10_000_000)).toBe(0)
  })
})

describe('measureValues', () => {
  it('carries the four measures', () => {
    expect(measureValues({ fps: 15, brightness: 42.5, change: 3.25, signature: 77 })).toEqual({
      frame_rate: 15,
      brightness: 42.5,
      scene_change: 3.25,
      frame_signature: 77
    })
  })

  it('leaves scene_change out when the change is null', () => {
    const values = measureValues({ fps: 15, brightness: 42.5, change: null, signature: 77 })
    expect(values).toEqual({ frame_rate: 15, brightness: 42.5, frame_signature: 77 })
    expect('scene_change' in values).toBe(false)
  })

  it('leaves frame_rate out when the rate is not measured yet', () => {
    const values = measureValues({ fps: null, brightness: 42.5, change: 3.25, signature: 77 })
    expect(values).toEqual({ brightness: 42.5, scene_change: 3.25, frame_signature: 77 })
    expect('frame_rate' in values).toBe(false)
  })
})

describe('measureNames', () => {
  it('takes the declared channel named for each quantity, else the bare quantity', () => {
    const names = measureNames([
      channel('cam.brightness'),
      channel('front.cam.frame_rate'),
      channel('frame_signature_raw'),
      channel('seen.scene_change', false)
    ])
    expect(names).toEqual({
      frame_rate: 'front.cam.frame_rate',
      brightness: 'cam.brightness',
      scene_change: 'scene_change',
      frame_signature: 'frame_signature'
    })
  })

  it('takes a declared bare name and the first of two declared matches', () => {
    const names = measureNames([channel('brightness'), channel('b.brightness')])
    expect(names.brightness).toBe('brightness')
  })

  it('reads no channels as the bare names', () => {
    expect(measureNames([])).toEqual({
      frame_rate: 'frame_rate',
      brightness: 'brightness',
      scene_change: 'scene_change',
      frame_signature: 'frame_signature'
    })
  })
})

describe('measurePacket', () => {
  const values = measureValues({ fps: 14, brightness: 61.5, change: 0.5, signature: 1234 })

  it('uses the declared names and gives every value its unit', () => {
    const names = measureNames([channel('cam.brightness'), channel('cam.frame_rate')])
    expect(measurePacket('usb:CAM-1', 1_700_000_000_000_000, 3, values, names)).toEqual({
      schema_version: 1,
      device_id: 'usb:CAM-1',
      ts_us: 1_700_000_000_000_000,
      seq: 3,
      values: {
        'cam.frame_rate': 14,
        'cam.brightness': 61.5,
        scene_change: 0.5,
        frame_signature: 1234
      },
      units: {
        'cam.frame_rate': 'Hz',
        'cam.brightness': '%',
        scene_change: '%',
        frame_signature: 'id'
      }
    })
  })

  it('uses the bare names with no declared channel', () => {
    const packet = measurePacket('usb:CAM-1', 5, 0, values, measureNames([]))
    expect(Object.keys(packet.values).sort()).toEqual(
      ['brightness', 'frame_rate', 'frame_signature', 'scene_change'].sort()
    )
    expect(Object.keys(packet.units).sort()).toEqual(Object.keys(packet.values).sort())
  })

  it('leaves out a measure with no value and a value that is not finite', () => {
    const packet = measurePacket(
      'usb:CAM-1',
      5,
      0,
      { frame_rate: Number.NaN, brightness: 10 },
      measureNames([])
    )
    expect(packet.values).toEqual({ brightness: 10 })
    expect(packet.units).toEqual({ brightness: '%' })
  })
})
