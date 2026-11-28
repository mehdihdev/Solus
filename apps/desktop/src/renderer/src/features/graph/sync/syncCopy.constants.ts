// The Sync section's words (SOLUSDEV-330 P8, spec 1.24; docs/wireflows/workspace.md "Sync section",
// `SYNC_COPY`, exact, but for one key: the block names `review` twice, the button's word and
// Review's panel, so the button's word is `reviewChanges`). The provider's word is data
// (`provider_label`), never a literal here.
import type { NoticeVia, ReviewChange, SyncPolicy } from './syncApi'

export const SYNC_COPY = {
  synced: (ago: string): string => `Synced ${ago}`,
  checked: (ago: string): string => `Checked ${ago}`,
  commit: (sha: string): string => ` · ${sha}`,
  changed: (n: number): string => `Source changed · ${n} ${n === 1 ? 'part' : 'parts'}`,
  changedNoParts: 'Source changed',
  noticed: (ago: string, via: string): string => `noticed ${ago} · ${via}`,
  notVerified: ' · not verified',
  via: {
    webhook: 'webhook',
    push: 'push',
    companion: 'your computer reported a change',
    sweep: 'sweep'
  } satisfies Record<NoticeVia, string>,
  syncNode: 'Sync this node',
  syncSource: 'Sync the whole source',
  /** The wireflow's `review: 'Review changes'`: the key `review` is the panel's block below. */
  reviewChanges: 'Review changes',
  policyTitle: 'When the source changes',
  policy: {
    tell_me: 'Tell me, and wait',
    automatic: 'Sync this node automatically',
    nothing: 'Do nothing'
  } satisfies Record<SyncPolicy, string>,
  isDefault: 'default',
  changedUpstream: 'changed upstream',
  appliesTo: (unit: string): string => `Applies to all of ${unit}`,
  appliesSource: 'Applies to the whole source',
  wholeSource: 'This source syncs as a whole.',
  cost: (n: number, provider: string | null): string =>
    `Syncing this node takes up to ${n} ${provider === null ? '' : `${provider} `}API calls (fewer when parts are unchanged).`,
  used: (used: number, allowance: number): string => `${used} of ${allowance} used this year.`,
  noticesFree: 'Change notices are free.',
  probes: 'Checking for changes costs up to 1 call per document per sweep.',
  notCounted: 'Calls used are not counted on this server.',
  degraded: 'The shared allowance is running low.',
  exhausted: 'The shared allowance is used up; syncing waits.',
  owner: (name: string, provider: string): string =>
    `Uses ${name}'s ${provider} account. Ask them to sync.`,
  olderConnection:
    'This source uses an older connection. Reconnect it from your account to sync it.',
  usedBy: 'Used by',
  twinChip: 'Live Bench twin',
  usedByLine: 'A sync shows what would change for these first.',
  notCurrent: 'This could not be read again; it may be out of date.',
  review: {
    title: 'What would change',
    fetching: (n: number): string => `Fetching: up to ${n} calls`,
    apply: 'Apply',
    discard: 'Discard',
    expires: (min: number): string => `This review is kept for ${min} more minutes.`,
    change: {
      added: 'added',
      renamed: 'renamed',
      moved: 'moved',
      geometry: 'shape changed',
      removed: 'removed',
      unchanged: 'unchanged'
    } satisfies Record<ReviewChange, string>,
    counts: (c: number, u: number, d: number): string => `${c} added · ${u} changed · ${d} removed`,
    stale: 'The source changed since this review. Review again.',
    failed: 'The review could not fetch this node.',
    applyFailed: 'The changes could not be applied. Apply again.',
    /** A review that expired while its Apply was followed (the API's `review_expired` words). */
    expired: 'This review has expired.',
    spent: (n: number): string => `${n} calls spent`
  }
} as const
