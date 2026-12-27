// SOLUSDEV-341: prints a PDF through the system's own print dialog. Chromium's PDF viewer draws it
// in a hidden, sandboxed window with no preload and no network, from a private temporary file that
// is removed afterwards.
import { BrowserWindow, session } from 'electron'
import { mkdtemp, rm, writeFile } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join } from 'node:path'

const PARTITION = 'solus-print'
/** The viewer paints a moment after the page's load event; printing earlier gives an empty sheet. */
const SETTLE_MS = 700
/** What Electron says when the person closes the dialog. */
const CANCELLED = /cancel/i

function offlineSession(): Electron.Session {
  const own = session.fromPartition(PARTITION)
  own.webRequest.onBeforeRequest(
    { urls: ['http://*/*', 'https://*/*', 'ws://*/*', 'wss://*/*'] },
    (_details, done) => done({ cancel: true })
  )
  return own
}

export async function printPdf(bytes: Uint8Array): Promise<boolean> {
  const folder = await mkdtemp(join(tmpdir(), 'solus-print-'))
  const window = new BrowserWindow({
    show: false,
    width: 1100,
    height: 850,
    webPreferences: {
      session: offlineSession(),
      plugins: true,
      sandbox: true,
      contextIsolation: true,
      nodeIntegration: false
    }
  })
  try {
    const file = join(folder, 'report.pdf')
    await writeFile(file, bytes, { mode: 0o600 })
    window.webContents.setWindowOpenHandler(() => ({ action: 'deny' }))
    await window.loadFile(file)
    window.webContents.on('will-navigate', (event) => event.preventDefault())
    await new Promise((done) => setTimeout(done, SETTLE_MS))
    return await new Promise<boolean>((resolve, reject) => {
      window.webContents.print({ silent: false, landscape: true }, (printed, reason) => {
        if (printed || CANCELLED.test(reason)) resolve(printed)
        else reject(new Error(`print failed: ${reason}`))
      })
    })
  } finally {
    if (!window.isDestroyed()) window.destroy()
    await rm(folder, { recursive: true, force: true })
  }
}
