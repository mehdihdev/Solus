// SOLUSDEV-342 — the packaged renderer's own origin (app://solus).
import { join } from 'node:path'
import { describe, expect, it, vi } from 'vitest'
import { isAppRendererUrl } from './diagnostics/diagnosticsIpc'
import {
  createRendererProtocolHandler,
  RENDERER_ORIGIN,
  RENDERER_SCHEME_PRIVILEGES,
  rendererBase,
  rendererFile,
  rendererUrl
} from './rendererProtocol'

const DEV = 'http://localhost:5173'
const ROOT = '/bundle/renderer'

describe('rendererUrl', () => {
  it('gives a packaged window the origin the API allows, never file:// or null', () => {
    expect(rendererUrl(undefined)).toBe('app://solus/index.html')
    expect(rendererUrl(undefined, '/sol-window')).toBe('app://solus/index.html#/sol-window')
    expect(RENDERER_ORIGIN).toBe('app://solus')
  })
  it('keeps the dev server in development', () => {
    expect(rendererUrl(DEV)).toBe(DEV)
    expect(rendererUrl(DEV, '/overlay')).toBe(`${DEV}#/overlay`)
  })
  it('bases the renderer checks on the same address', () => {
    expect(rendererBase(undefined)).toBe('app://solus/index.html')
    expect(isAppRendererUrl(rendererUrl(undefined, '/overlay'), rendererBase(undefined))).toBe(true)
    for (const other of ['app://solus/gone', 'app://solus.evil/index.html', 'file:///index.html'])
      expect(isAppRendererUrl(other, rendererBase(undefined))).toBe(false)
    expect(rendererBase(DEV)).toBe(DEV)
  })
})

describe('the scheme', () => {
  it('is a real, secure origin that may call the API', () => {
    expect(RENDERER_SCHEME_PRIVILEGES).toMatchObject({
      standard: true,
      secure: true,
      supportFetchAPI: true,
      corsEnabled: true
    })
    expect(RENDERER_SCHEME_PRIVILEGES).not.toHaveProperty('bypassCSP')
  })
})

describe('rendererFile', () => {
  it.each([
    ['app://solus/index.html', 'index.html', 'text/html; charset=utf-8'],
    ['app://solus/', 'index.html', 'text/html; charset=utf-8'],
    ['app://solus/index.html?x=1#/overlay', 'index.html', 'text/html; charset=utf-8'],
    ['app://solus/assets/index-Ab_1.js', 'assets/index-Ab_1.js', 'text/javascript; charset=utf-8'],
    ['app://solus/assets/worker.mjs', 'assets/worker.mjs', 'text/javascript; charset=utf-8'],
    ['app://solus/assets/a.css', 'assets/a.css', 'text/css; charset=utf-8'],
    ['app://solus/assets/a.svg', 'assets/a.svg', 'image/svg+xml'],
    ['app://solus/assets/a.woff2', 'assets/a.woff2', 'font/woff2'],
    ['app://solus/assets/a.woff', 'assets/a.woff', 'font/woff']
  ])('serves %s', (url, path, type) => {
    expect(rendererFile(url, ROOT)).toEqual({ path: join(ROOT, path), type })
  })
  it.each([
    'app://evil/index.html',
    'app://solus.evil/index.html',
    'app://solus:81/index.html',
    'app://user@solus/index.html',
    'file:///etc/passwd',
    'app://solus/%2e%2e%2fmain/index.js',
    'app://solus/assets/..%2f..%2fmain%2findex.js',
    'app://solus/assets/..%5c..%5cmain.js',
    'app://solus/.env',
    'app://solus/assets/.hidden.js',
    'app://solus/assets/%00.js',
    'app://solus/%E0%A4%A.js',
    'app://solus/assets/unknown.exe',
    'app://solus/assets',
    'not a url'
  ])('refuses %s', (url) => {
    expect(rendererFile(url, ROOT)).toBeNull()
  })
  it('cannot be walked out of the bundle by dot segments', () => {
    const found = rendererFile('app://solus/../../main/index.js', ROOT)
    expect(found?.path.startsWith(`${ROOT}/`)).toBe(true)
  })
})

describe('createRendererProtocolHandler', () => {
  it('answers with the file, its fixed type and nosniff', async () => {
    const read = vi.fn(async () => new Uint8Array([1, 2]))
    const res = await createRendererProtocolHandler(ROOT, read)({ url: 'app://solus/a.js' })
    expect(res.status).toBe(200)
    expect(res.headers.get('content-type')).toBe('text/javascript; charset=utf-8')
    expect(res.headers.get('x-content-type-options')).toBe('nosniff')
    expect(new Uint8Array(await res.arrayBuffer())).toEqual(new Uint8Array([1, 2]))
    expect(read).toHaveBeenCalledWith(join(ROOT, 'a.js'))
  })
  it('answers 404 without reading for a refused address, and for a missing file', async () => {
    const read = vi.fn(async () => {
      throw new Error('ENOENT')
    })
    const handle = createRendererProtocolHandler(ROOT, read)
    expect((await handle({ url: 'app://evil/a.js' })).status).toBe(404)
    expect(read).not.toHaveBeenCalled()
    expect((await handle({ url: 'app://solus/gone.js' })).status).toBe(404)
  })
})
