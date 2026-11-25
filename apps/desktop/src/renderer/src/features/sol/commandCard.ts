// SOLUSDEV-317: presentation helpers for command approval cards
// (docs/wireflows/sol-page.md "Command execution"). PURE and presentation-only:
// the header is read from the server's verbatim rows, the renderer classifies
// nothing, and every value renders as plain text.
import type { PendingConfirmation } from '../../lib/api/solStream'
import type { ConfirmationOutcome } from '../../lib/api/resources'

/** Tools an approved call of which never resumes SOL (code-command-execution.md §5.5, amended by
 *  SOLUSDEV-330): input to a running process wakes SOL instead (§11.3), and a question is
 *  answered, never decided. Every other approval resumes. The server's list
 *  (agent/command_gate.py NO_RESUME_TOOLS) is the authority, and it decides each resume; pytest
 *  writes it to shared-types/fixtures/action-gate/_no_resume_tools.json and commandCard.test.ts
 *  holds this copy to that file. Never edit one side alone. */
export const NO_RESUME_TOOLS: ReadonlySet<string> = new Set(['ask_user', 'code.process_input'])

/** Tools whose card shows the command header and accepts Cmd/Ctrl+Enter (§5.1, §11.3).
 *  Presentation only. */
export const COMMAND_TOOLS: ReadonlySet<string> = new Set([
  'code.exec',
  'code.process_start',
  'code.run',
  'code.test',
  'code.install',
  'code.create_environment',
  'code.profile_capture',
  'code.process_input'
])

/** Tools whose approved call streams incremental output (§5.4). drive.step's
 *  output is its progress lines (sol-drive.md §4), read by the A3 strip. The two
 *  board tools stream the write, the read back and the comparison builds; the
 *  Hardware slot shows their newest line on the pressed card (SOLUSDEV-326 P5). */
const OUTPUT_TOOLS: ReadonlySet<string> = new Set([
  'code.exec',
  'code.run',
  'code.test',
  'drive.step',
  'code.arduino_upload',
  'code.arduino_read_chip'
])

const RISK_TOKEN = /^[a-z_]{1,32}$/
const SANDBOX_KINDS = ['sandbox-exec', 'landlock']
/** The first JSON string of an argv array, even when the row is a partial chunk. */
const FIRST_ARG = /^\s*\[\s*("(?:[^"\\]|\\.)*")/

export function isCommandTool(tool: string): boolean {
  return COMMAND_TOOLS.has(tool)
}

export function resumesAfterApproval(tool: string): boolean {
  return !NO_RESUME_TOOLS.has(tool)
}

export function hasCommandOutput(tool: string): boolean {
  return OUTPUT_TOOLS.has(tool)
}

export interface CommandHeader {
  readonly program: string | null
  readonly risks: readonly string[]
  readonly sandboxed: boolean
}

function rowValue(pending: PendingConfirmation, match: (label: string) => boolean): string | null {
  const row = pending.preview.find((r) => match(r.label))
  return row ? (row.after ?? row.before) : null
}

function basename(path: string): string | null {
  const name = path.split('/').filter(Boolean).pop()
  return name ?? null
}

function firstArg(command: string): string | null {
  const match = FIRST_ARG.exec(command)
  if (!match) return null
  try {
    const value: unknown = JSON.parse(match[1])
    return typeof value === 'string' ? value : null
  } catch {
    return null
  }
}

function programOf(pending: PendingConfirmation): string | null {
  // `process` names the target of a code.process_input card (§11.2).
  const program = rowValue(pending, (label) => label === 'program' || label === 'process')
  if (program) return basename(program)
  const command = rowValue(pending, (label) => label === 'command' || label === 'command 1/1')
  const chunk = command ?? rowValue(pending, (label) => /^command 1\/\d+$/.test(label))
  const argv0 = chunk ? firstArg(chunk) : null
  return argv0 ? basename(argv0) : null
}

function risksOf(pending: PendingConfirmation): string[] {
  const risk = rowValue(pending, (label) => label === 'risk')
  if (!risk) return []
  return risk
    .split(',')
    .map((token) => token.trim())
    .filter((token) => RISK_TOKEN.test(token))
}

/** The card header for a command tool; null for every other card. */
export function commandHeader(pending: PendingConfirmation): CommandHeader | null {
  if (!isCommandTool(pending.tool)) return null
  const sandbox = rowValue(pending, (label) => label === 'sandbox') ?? ''
  return {
    program: programOf(pending),
    risks: risksOf(pending),
    sandboxed: SANDBOX_KINDS.some((kind) => sandbox.startsWith(kind))
  }
}

export interface CommandLine {
  /** argv after the program, shell-quoted for display; null when the command
   *  is chunked or is not a plain JSON string array (the rows still show it). */
  readonly args: readonly string[] | null
  readonly cwd: string | null
  /** True when the program or an argument holds a control, bidi or zero-width
   *  character: the line could read as a different command, so the card warns. */
  readonly hasHidden: boolean
}

/** Characters that change how the line reads without being seen: C0/C1
 *  controls, bidi embeddings/overrides/isolates and marks, zero-width and
 *  invisible formatting characters. */
const HIDDEN =
  // eslint-disable-next-line no-control-regex -- matching controls is the point
  /[\u0000-\u001f\u007f-\u009f\u00ad\u061c\u115f\u1160\u180e\u200b-\u200f\u202a-\u202e\u2060-\u2064\u2066-\u206f\ufeff\ufff9-\ufffb]/g

/** `text` with every hidden character shown as a visible ⟨U+XXXX⟩ marker. */
export function revealHidden(text: string): string {
  return text.replace(
    HIDDEN,
    (ch) => `⟨U+${ch.codePointAt(0)!.toString(16).toUpperCase().padStart(4, '0')}⟩`
  )
}

function hasHiddenChars(text: string): boolean {
  return text.search(HIDDEN) !== -1
}

const SHELL_SAFE = /^[A-Za-z0-9_@%+=:,./-]+$/

/** One argument as a POSIX shell would need it written — display only. */
function shellQuote(arg: string): string {
  const shown = revealHidden(arg)
  return SHELL_SAFE.test(shown) ? shown : `'${shown.replace(/'/g, `'\\''`)}'`
}

function argvOf(text: string): readonly string[] | null {
  try {
    const value: unknown = JSON.parse(text)
    if (!Array.isArray(value) || !value.every((arg) => typeof arg === 'string')) return null
    return value as string[]
  } catch {
    return null
  }
}

/** The card's one-line command, read from the verbatim rows (presentation only). */
export function commandLine(pending: PendingConfirmation): CommandLine {
  const command = rowValue(pending, (label) => label === 'command' || label === 'command 1/1')
  const argv = command === null ? null : argvOf(command)
  const program = rowValue(pending, (label) => label === 'program' || label === 'process')
  return {
    args: argv === null ? null : argv.slice(1).map(shellQuote),
    cwd: rowValue(pending, (label) => label === 'cwd'),
    hasHidden: [program, ...(argv ?? [])].some((part) => part !== null && hasHiddenChars(part))
  }
}

const REASON_CAP = 200

/** The exit status shown under a finished command's retained output. A command
 *  that ran and failed arrives as `{ok: false, exit_code: N}`, so the exit code
 *  wins over `ok`; only `ok: false` with no exit code is a refusal (§7a). */
export function commandExitStatus(outcome: ConfirmationOutcome): string {
  const value = outcome.value ?? {}
  if (value.timed_out === true) return 'timed out'
  if (typeof value.exit_code === 'number') return `exited ${value.exit_code}`
  if (value.ok === false) {
    const reason = typeof value.reason === 'string' ? value.reason : 'not run'
    return `refused: ${reason.slice(0, REASON_CAP)}`
  }
  return 'finished'
}
