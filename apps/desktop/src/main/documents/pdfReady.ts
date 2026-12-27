// SOLUSDEV-341: Chromium's PDF viewer reports "loaded" before it has drawn anything, and printing
// then gives one blank sheet. A trial print to memory tells when every page is really there.
const PAGE = /\/Type\s*\/Page(?![A-Za-z])/g

/** Pages in a PDF whose objects are plain text, as the report's and Chromium's own are. */
export function pageCount(bytes: Uint8Array): number {
  return Buffer.from(bytes).toString('latin1').match(PAGE)?.length ?? 0
}

export async function whenDrawn(
  trialPrint: () => Promise<Uint8Array>,
  pages: number,
  { everyMs = 250, withinMs = 15_000 } = {}
): Promise<void> {
  if (pages === 0) throw new Error('the PDF has no pages that can be counted')
  const end = Date.now() + withinMs
  while (pageCount(await trialPrint()) < pages) {
    if (Date.now() > end) throw new Error('the PDF was not drawn in time')
    await new Promise((done) => setTimeout(done, everyMs))
  }
}
