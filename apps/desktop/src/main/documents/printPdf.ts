// SOLUSDEV-341: prints a PDF through the system's own print dialog. Chromium's PDF viewer draws it
// in a hidden, sandboxed window with no preload that can go nowhere else, from a private temporary
// file that is removed afterwards. It must be the default session: the viewer does not load in any
// other, and the print is blank.
import { BrowserWindow } from 'electron'
import { mkdtemp, rm, writeFile } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { pageCount, whenDrawn } from './pdfReady'
import { PRINT_FOLDER } from './oldPrints'

/** What Electron says when the person closes the dialog. */
const CANCELLED = /cancel/i

export async function printPdf(bytes: Uint8Array): Promise<boolean> {
  const folder = await mkdtemp(join(tmpdir(), PRINT_FOLDER))
  const window = new BrowserWindow({
    show: false,
    width: 1100,
    height: 850,
    webPreferences: {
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
    window.webContents.on('will-navigate', (event) => event.preventDefault())
    await window.loadFile(file)
    await whenDrawn(
      () => window.webContents.printToPDF({ preferCSSPageSize: true }),
      pageCount(bytes)
    )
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
