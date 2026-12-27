// SOLUSDEV-341: Chromium's PDF viewer reports "loaded" before it has drawn anything, and printing
// then gives one blank sheet. A trial print to memory tells when every page is really there.
const PAGE = /\/Type\s*\/Page(?![A-Za-z])/g

/** Pages in a PDF whose objects are plain text, as the report's and Chromium's own are. */
export function pageCount(bytes: Uint8Array): number {
  return Buffer.from(bytes).toString('latin1').match(PAGE)?.length ?? 0
}

const LATE = 'the PDF was not drawn in time'

/** `work`, or an error at `end`: a trial print that never answers must not hold the viewer. */
async function before<T>(end: number, work: Promise<T>): Promise<T> {
  let timer: NodeJS.Timeout | undefined
  const late = new Promise<never>((_, reject) => {
    timer = setTimeout(() => reject(new Error(LATE)), Math.max(0, end - Date.now()))
  })
  try {
    return await Promise.race([work, late])
  } finally {
    clearTimeout(timer)
  }
}

export async function whenDrawn(
  trialPrint: () => Promise<Uint8Array>,
  pages: number,
  { everyMs = 250, withinMs = 15_000 } = {}
): Promise<void> {
  if (pages === 0) throw new Error('the PDF has no pages that can be counted')
  const end = Date.now() + withinMs
  // Before the viewer has any page, Chromium refuses the print: not ready yet, like a blank one.
  const drawn = async (): Promise<number> =>
    pageCount(
      await before(
        end,
        trialPrint().catch(() => new Uint8Array())
      )
    )
  while ((await drawn()) < pages) {
    if (Date.now() > end) throw new Error(LATE)
    await new Promise((done) => setTimeout(done, everyMs))
  }
}
