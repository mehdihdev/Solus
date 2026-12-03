// SOLUSDEV-330: the gates a board model passes before three.js parses it. The model comes from
// the person's own companion through the API (`routers/board_models.py`), which checked it too;
// it is still untrusted bytes here (CLAUDE.md §7): a GLB by its own header, within the cap, and
// it may load nothing from outside itself.

/** The API's own bound (`bridge/service.py:MAX_TOOL_MODEL_BYTES`). */
export const MAX_MODEL_BYTES = 8 * 1024 * 1024
const HEADER_BYTES = 12
const GLTF_MAGIC = 0x46546c67 // 'glTF' read little-endian

/** A version-2 binary glTF whose stated length is its size, within `MAX_MODEL_BYTES`. */
export function isGlb(buffer: ArrayBuffer): boolean {
  if (buffer.byteLength < HEADER_BYTES || buffer.byteLength > MAX_MODEL_BYTES) return false
  const view = new DataView(buffer)
  return (
    view.getUint32(0, true) === GLTF_MAGIC &&
    view.getUint32(4, true) === 2 &&
    view.getUint32(8, true) === buffer.byteLength
  )
}

/** The loader's URL guard: a model may read only its own embedded data (the `data:`/`blob:` URLs
 *  the loader makes from the GLB's own buffers); anything else becomes an empty data URL. */
export function modelUrl(url: string): string {
  return url.startsWith('data:') || url.startsWith('blob:') ? url : 'data:,'
}

const JSON_CHUNK = 0x4e4f534a // 'JSON' read little-endian

/** Whether the GLB's JSON declares images (or cannot be read): a texture can decode to a bitmap
 *  far larger than its bytes, and KiCad's board export carries none, so such a model is refused. */
export function glbHasImages(buffer: ArrayBuffer): boolean {
  try {
    const view = new DataView(buffer)
    const length = view.getUint32(HEADER_BYTES, true)
    if (view.getUint32(HEADER_BYTES + 4, true) !== JSON_CHUNK) return true
    const text = new TextDecoder().decode(new Uint8Array(buffer, HEADER_BYTES + 8, length))
    const json: unknown = JSON.parse(text)
    const images = (json as { images?: unknown } | null)?.images
    return Array.isArray(images) ? images.length > 0 : images !== undefined
  } catch {
    return true
  }
}
