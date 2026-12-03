// SOLUSDEV-330: the orbit viewer parses a board model in memory; these are its gates.
import { describe, expect, it } from 'vitest'
import { MAX_MODEL_BYTES, isGlb, modelUrl } from './boardModel'

function glb(version = 2, magic = 'glTF', extra = 0): ArrayBuffer {
  const bytes = new Uint8Array(20 + extra)
  bytes.set(new TextEncoder().encode(magic), 0)
  const view = new DataView(bytes.buffer)
  view.setUint32(4, version, true)
  view.setUint32(8, bytes.length, true)
  return bytes.buffer
}

describe('isGlb', () => {
  it('accepts a version-2 binary glTF whose stated length is its size', () => {
    expect(isGlb(glb())).toBe(true)
  })

  it('refuses other magic, other versions, a wrong length, too few bytes or too many', () => {
    const lying = new Uint8Array(glb())
    new DataView(lying.buffer).setUint32(8, 999, true)
    expect(isGlb(glb(2, 'gltf'))).toBe(false)
    expect(isGlb(glb(1))).toBe(false)
    expect(isGlb(lying.buffer)).toBe(false)
    expect(isGlb(new ArrayBuffer(8))).toBe(false)
    expect(isGlb(glb(2, 'glTF', MAX_MODEL_BYTES))).toBe(false)
  })
})

describe('modelUrl', () => {
  it('lets only the model its own embedded data through', () => {
    expect(modelUrl('data:application/octet-stream;base64,AA')).toBe(
      'data:application/octet-stream;base64,AA'
    )
    expect(modelUrl('blob:http://localhost:5173/x')).toBe('blob:http://localhost:5173/x')
    for (const outside of ['https://evil.test/x.bin', 'file:///etc/passwd', 'textures/a.png']) {
      expect(modelUrl(outside)).toBe('data:,')
    }
  })
})
