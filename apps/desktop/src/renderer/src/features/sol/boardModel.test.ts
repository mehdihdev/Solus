// SOLUSDEV-330: the orbit viewer parses a board model in memory; these are its gates.
import { describe, expect, it } from 'vitest'
import { MAX_MODEL_BYTES, glbHasImages, isGlb, modelUrl } from './boardModel'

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

function glbWith(json: object): ArrayBuffer {
  const text = new TextEncoder().encode(JSON.stringify(json))
  const padded = new Uint8Array(Math.ceil(text.length / 4) * 4).fill(0x20)
  padded.set(text)
  const total = 12 + 8 + padded.length
  const bytes = new Uint8Array(total)
  const view = new DataView(bytes.buffer)
  bytes.set(new TextEncoder().encode('glTF'), 0)
  view.setUint32(4, 2, true)
  view.setUint32(8, total, true)
  view.setUint32(12, padded.length, true)
  view.setUint32(16, 0x4e4f534a, true) // 'JSON'
  bytes.set(padded, 20)
  return bytes.buffer
}

describe('glbHasImages', () => {
  it('flags a model that embeds images (a texture could decode to a huge bitmap)', () => {
    expect(glbHasImages(glbWith({ asset: { version: '2.0' } }))).toBe(false)
    expect(glbHasImages(glbWith({ images: [{ uri: 'data:image/png;base64,AA' }] }))).toBe(true)
  })

  it('treats an unreadable JSON chunk as unsafe', () => {
    expect(glbHasImages(glb())).toBe(true)
  })
})
