// SOLUSDEV-341: a print's temporary folder is removed when it ends. One left by a crash holds
// somebody's design, so it goes at the next start.
import { lstat, readdir, rm } from 'node:fs/promises'
import { join } from 'node:path'

export const PRINT_FOLDER = 'solus-print-'
/** Another running Solus may be printing right now: only older folders go. */
const OLD_MS = 60 * 60 * 1000

export async function removeOldPrints(temporary: string, now = Date.now()): Promise<void> {
  const names = await readdir(temporary)
  const ours = names.filter((name) => name.startsWith(PRINT_FOLDER))
  await Promise.allSettled(
    ours.map(async (name) => {
      const folder = join(temporary, name)
      const found = await lstat(folder)
      if (!found.isDirectory() || now - found.mtimeMs < OLD_MS) return
      await rm(folder, { recursive: true, force: true })
    })
  )
}
