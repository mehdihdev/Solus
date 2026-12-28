// SOLUSDEV-341: the composer's one command. Solus runs it; it never reaches the model.
export const REPORT_COMMAND = '/report'

/** The text is on its way to being the command: offer it. */
export function offersReport(input: string): boolean {
  const text = input.trimEnd().toLowerCase()
  return text.startsWith('/') && REPORT_COMMAND.startsWith(text)
}

/** The text is the command, with or without words after it. */
export function isReport(input: string): boolean {
  return /^\/report(\s|$)/i.test(input.trim())
}
