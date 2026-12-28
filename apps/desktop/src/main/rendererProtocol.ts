// SOLUSDEV-342 — the address the app's own windows load from.
//
// From `file://` a packaged window has the origin `null`, which any page can
// also have, so the API can never allow it. Packaged windows load from
// `app://solus` instead: a real origin the API can name in SOLUS_CORS_ORIGINS.
// Development keeps the Vite dev server.
//
// The handler serves only the built renderer folder. index.ts registers the
// scheme before app ready and installs the handler after; no Electron import
// here, so it is fully unit-testable.
import { extname, join } from 'node:path'

export const RENDERER_SCHEME = 'app'
const RENDERER_HOST = 'solus'
export const RENDERER_ORIGIN = `${RENDERER_SCHEME}://${RENDERER_HOST}`
const INDEX = 'index.html'

/** `standard` + `secure` make it a real, trusted origin (storage, camera, CSP
 *  `'self'`); fetch and CORS let the page call the API. It never bypasses CSP. */
export const RENDERER_SCHEME_PRIVILEGES = {
  standard: true,
  secure: true,
  supportFetchAPI: true,
  corsEnabled: true
} as const

const CONTENT_TYPES: Readonly<Record<string, string>> = {
  '.html': 'text/html; charset=utf-8',
  '.js': 'text/javascript; charset=utf-8',
  '.mjs': 'text/javascript; charset=utf-8',
  '.css': 'text/css; charset=utf-8',
  '.json': 'application/json; charset=utf-8',
  '.wasm': 'application/wasm',
  '.svg': 'image/svg+xml',
  '.png': 'image/png',
  '.jpg': 'image/jpeg',
  '.webp': 'image/webp',
  '.woff': 'font/woff',
  '.woff2': 'font/woff2'
}

/** One path segment: no separators, no control characters, never a dot-file. */
const SEGMENT = /^[A-Za-z0-9_@-][A-Za-z0-9_@.-]*$/

/** The app's own URL prefix, for deciding whether a page is the Solus renderer. */
export function rendererBase(devServer: string | undefined): string {
  return devServer ?? RENDERER_ORIGIN
}

/** What a window loads; `hash` picks the surface (`/sol-window`, `/overlay` …). */
export function rendererUrl(devServer: string | undefined, hash?: string): string {
  const page = devServer ?? `${RENDERER_ORIGIN}/${INDEX}`
  return hash === undefined ? page : `${page}#${hash}`
}

/** The bundled file behind `url`, or null for anything that is not one. */
export function rendererFile(url: string, root: string): { path: string; type: string } | null {
  let parsed: URL
  let pathname: string
  try {
    parsed = new URL(url)
    pathname = decodeURIComponent(parsed.pathname)
  } catch {
    return null
  }
  if (parsed.protocol !== `${RENDERER_SCHEME}:` || parsed.host !== RENDERER_HOST) return null
  if (parsed.username || parsed.password) return null
  const segments = (pathname === '/' ? INDEX : pathname.slice(1)).split('/')
  if (!segments.every((segment) => SEGMENT.test(segment))) return null
  const type = CONTENT_TYPES[extname(segments[segments.length - 1]).toLowerCase()]
  return type === undefined ? null : { path: join(root, ...segments), type }
}

const notFound = (): Response => new Response(null, { status: 404 })

/** `protocol.handle(RENDERER_SCHEME, …)`. Never throws: every failure is a 404. */
export function createRendererProtocolHandler(
  root: string,
  read: (path: string) => Promise<Uint8Array>
): (request: { url: string }) => Promise<Response> {
  return async ({ url }) => {
    const file = rendererFile(url, root)
    if (file === null) return notFound()
    try {
      return new Response(new Uint8Array(await read(file.path)), {
        headers: { 'content-type': file.type, 'x-content-type-options': 'nosniff' }
      })
    } catch (error) {
      console.warn(`[renderer] ${file.path}: ${error instanceof Error ? error.message : error}`)
      return notFound()
    }
  }
}
