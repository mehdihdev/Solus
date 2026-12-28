import { is } from '@electron-toolkit/utils'

/** The Vite dev server's address, or undefined when the built renderer is used. */
export function devServerUrl(): string | undefined {
  return (is.dev && process.env['ELECTRON_RENDERER_URL']) || undefined
}
