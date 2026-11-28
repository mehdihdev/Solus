// SOLUSDEV-327 — Solus-authored per-screen copy for the SOL sidebar (sol-sidebar.md §6).
// The only non-constant input is the focused entity's display name, which is graph content:
// it is collapsed to one line and capped, and rendered as text only.

export interface SidebarCopy {
  /** Mono header tag naming SOL's scope. */
  tag: string
  /** SOL's first line on an empty conversation. */
  greeting: string
  /** Starting questions; a chip sends its text. */
  suggestions: readonly string[]
  placeholder: string
}

export const MAX_TAG_NAME = 32

/** The line over a conversation's restored open rows: questions only, or anything else. */
export const RESTORED_QUESTIONS_HEADING = 'Waiting for your answer'
export const RESTORED_APPROVALS_HEADING = 'Awaiting your approval'

interface ScreenCopy {
  label: string
  greeting: string
  suggestions: readonly string[]
  placeholder: string
}

const GENERIC_GREETING = 'Ask SOL about this project.'
const GENERIC_PLACEHOLDER = 'Ask SOL anything'
/** State 1 of the bench (live-bench.md §12): the one fixed line of SOL's column there. */
const EMPTY_BENCH_GREETING =
  'Nothing is on the bench yet. Press the plus to add hardware you have onboarded, ' +
  'a CAD node, a Simulation scene or a recording.'

const LABELS: Readonly<Record<string, string>> = {
  home: 'HOME',
  workspace: 'WORKSPACE',
  // The bench's tag says what SOL is given there: the bench block (SOLUSDEV-330).
  bench: 'LIVE BENCH · sees the bench',
  hardware: 'HARDWARE',
  store: 'STORE',
  billing: 'BILLING',
  settings: 'SETTINGS',
  alert: 'ALERT',
  'ext-page': 'EXTENSION'
}

const SCREENS: Readonly<Record<string, Omit<ScreenCopy, 'label'>>> = {
  workspace: {
    greeting: 'I can see the workspace graph. Ask about any node, or how two connect.',
    suggestions: ["What does this project's graph cover?", 'Is anything wired inconsistently?'],
    placeholder: 'Ask about the workspace'
  },
  bench: {
    greeting: 'Ask SOL about anything on the bench.',
    suggestions: ['What should I test first?', 'What can I put on the bench?'],
    placeholder: 'Ask SOL about anything on the bench'
  },
  hardware: {
    greeting:
      'SOL sees what is plugged into this computer. Plug something in, or tell it what you have.',
    suggestions: ['What is plugged in?', "What does the workspace describe that isn't here?"],
    placeholder: 'Ask SOL, or tell it what you have'
  },
  home: {
    greeting: 'Ask about this project, or what changed since you were last here.',
    suggestions: ['What changed recently?', 'What should I work on next?'],
    placeholder: GENERIC_PLACEHOLDER
  }
}

function screenCopy(screen: string): ScreenCopy {
  const label = LABELS[screen] ?? screen.toUpperCase()
  const own = SCREENS[screen]
  return own
    ? { label, ...own }
    : { label, greeting: GENERIC_GREETING, suggestions: [], placeholder: GENERIC_PLACEHOLDER }
}

/** Bidi overrides/isolates and zero-width marks: removed, so a part name cannot visually
 *  reorder or hide text in the tag. */
const INVISIBLE = /[\u200b-\u200f\u202a-\u202e\u2066-\u2069\ufeff]/g
// eslint-disable-next-line no-control-regex
const SPACING = /[\s\u0000-\u001f\u007f]+/g

/** One line, capped — never markup, never multi-line ingested text in the header. */
function tagName(name: string | null): string | null {
  const flat = (name ?? '').replace(INVISIBLE, '').replace(SPACING, ' ').trim()
  if (!flat) return null
  // Code points, not UTF-16 units: the cap never splits a surrogate pair.
  const points = Array.from(flat)
  return points.length > MAX_TAG_NAME ? `${points.slice(0, MAX_TAG_NAME - 1).join('')}…` : flat
}

/** What the sidebar is told about the Live Bench it sits beside. */
export interface BenchSidebarState {
  /** Nothing is on the bench (no item in the window model). */
  empty: boolean
}

/** `bench` matters on the Live Bench only: an empty bench is greeted with how to start. */
export function sidebarCopy(
  screen: string,
  focusedName: string | null,
  bench?: BenchSidebarState
): SidebarCopy {
  const copy = screenCopy(screen)
  const name = screen === 'workspace' ? tagName(focusedName) : null
  const emptyBench = screen === 'bench' && bench?.empty === true
  return {
    tag: name ? `${copy.label} · ${name}` : copy.label,
    greeting: emptyBench ? EMPTY_BENCH_GREETING : copy.greeting,
    suggestions: copy.suggestions,
    placeholder: copy.placeholder
  }
}
