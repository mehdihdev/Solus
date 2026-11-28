/**
 * The sessions bar's chip rule (live-bench.md §11): what each recent run reads as, newest
 * first, at most four. Pure: runs and a clock in, labels out. Every word comes from
 * `BENCH_COPY.sessions`.
 */
import { BENCH_COPY } from '../benchCopy.constants'
import type { RunSummary } from '../runs/runsApi'

export const SESSION_CHIPS_MAX = 4

/** `recording` is drawn in `--err`, `imported` in `--sw`. */
export type RunChipTone = 'recording' | 'imported' | 'run'

export interface BenchRunChip {
  run: RunSummary
  label: string
  tone: RunChipTone
}

const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec']
const MS_PER_SECOND = 1000
/** The copy's middle dot; `BENCH_COPY.sessions` has no imported-chip formatter of its own. */
const SEP = ' · '

type DayWord = 'today' | 'yesterday' | 'older'

const pad2 = (n: number): string => String(n).padStart(2, '0')

const startOfDay = (ms: number, daysBack = 0): number => {
  const d = new Date(ms)
  return new Date(d.getFullYear(), d.getMonth(), d.getDate() - daysBack).getTime()
}

const dayWord = (ms: number, now: number): DayWord => {
  if (ms >= startOfDay(now)) return 'today'
  return ms >= startOfDay(now, 1) ? 'yesterday' : 'older'
}

/** `17 Nov`. */
const dayMonth = (ms: number): string => {
  const d = new Date(ms)
  return `${d.getDate()} ${MONTHS[d.getMonth()]}`
}

/** `14:05`, local time. */
const clockTime = (ms: number): string => {
  const d = new Date(ms)
  return `${pad2(d.getHours())}:${pad2(d.getMinutes())}`
}

const parsed = (stamp: string | null): number | null => {
  if (stamp === null) return null
  const ms = Date.parse(stamp)
  return Number.isFinite(ms) ? ms : null
}

const isImported = (run: RunSummary): boolean =>
  run.origin === 'recorded' || run.subject?.source === 'recording'

/** An imported run's day: its record's end. A session file's import stamps it when opened (`opened`);
 *  a recording opened from a file keeps its own recorded end (`recorded`). */
const openedLabel = (run: RunSummary, now: number): string => {
  const opened = parsed(run.ended_at) ?? parsed(run.started_at) ?? now
  const word = dayWord(opened, now)
  const when = word === 'older' ? dayMonth(opened) : word
  const { sessions } = BENCH_COPY
  // The subject's kind, not its source: a session file's `recorded` origin also reads `recording`.
  const said = run.subject?.kind === 'recording' ? sessions.recordedOn : sessions.opened
  return `${run.name}${SEP}${said(when)}`
}

const finishedLabel = (run: RunSummary, now: number): string => {
  const chip = BENCH_COPY.sessions.chip
  const started = parsed(run.started_at) ?? now
  const ended = parsed(run.ended_at)
  // Rounded up to the whole second: a recording that ran never reads `0 s`.
  const ms =
    ended === null ? 0 : Math.ceil(Math.max(0, ended - started) / MS_PER_SECOND) * MS_PER_SECOND
  const named = run.name.trim() !== ''
  const name = named ? run.name : clockTime(started)
  const word = dayWord(started, now)
  if (word === 'today') return named ? chip.today(name, ms) : chip.unnamedToday(name, ms)
  if (word === 'yesterday') return chip.yesterday(name, ms)
  return chip.older(dayMonth(started), name, ms)
}

const toneOf = (run: RunSummary): RunChipTone => {
  if (run.status === 'running') return 'recording'
  return isImported(run) ? 'imported' : 'run'
}

/** What one run reads as, in the bar and in the "All sessions" list. */
export function sessionChipLabel(run: RunSummary, now: number): string {
  const tone = toneOf(run)
  if (tone === 'recording') {
    const started = parsed(run.started_at) ?? now
    return BENCH_COPY.sessions.recording((now - started) / MS_PER_SECOND)
  }
  return tone === 'imported' ? openedLabel(run, now) : finishedLabel(run, now)
}

/** The instant a chip is worded from: an import's opening, any other run's start. */
const recency = (run: RunSummary): number =>
  (isImported(run) ? (parsed(run.ended_at) ?? parsed(run.started_at)) : parsed(run.started_at)) ?? 0

const newestFirst = (a: RunSummary, b: RunSummary): number => {
  const diff = recency(b) - recency(a)
  return diff !== 0 ? diff : a.id.localeCompare(b.id)
}

/** The bar's chips: newest first, at most four. The input is not changed. */
export function sessionChips(runs: readonly RunSummary[], now: number): BenchRunChip[] {
  return [...runs]
    .sort(newestFirst)
    .slice(0, SESSION_CHIPS_MAX)
    .map((run) => ({ run, label: sessionChipLabel(run, now), tone: toneOf(run) }))
}

/** `Sessions · 3`, `Sessions · 50+` with a next page, the empty line with none at all. */
export function sessionsCountLabel(count: number, hasMore: boolean): string {
  if (count === 0 && !hasMore) return BENCH_COPY.sessions.empty
  return BENCH_COPY.sessions.label(count, hasMore)
}
