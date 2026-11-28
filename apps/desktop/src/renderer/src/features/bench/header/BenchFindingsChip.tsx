/**
 * The header's findings chip (live-bench.md §3, §10): `1 finding` / `3 findings`, drawn only with
 * findings. It opens the list, a dialog named `Findings`: the existing finding card per finding,
 * on the bench surface (its Explain and Propose a fix open the SOL sidebar), each with its tag
 * before it. The shell's finding hand-off (`openOn`) opens the list with that card expanded; a
 * finding the bench's own list does not hold (its part is not on the bench, or it is no longer
 * open) is read by id and shown first, so a SOL citation always opens its finding. A findings
 * read that failed is said in the chip's place, with Retry, never drawn as "no findings". A click
 * on a tag closes the list and asks the screen to jump to the finding's window.
 */
import { useEffect, useId, useRef, useState } from 'react'
import type { Finding } from '../../../lib/api/findings'
import { BENCH_COPY } from '../benchCopy.constants'
import { useBenchFindingFocusStore } from '../findings/benchFindingFocusStore'
import { FindingCard } from '../findings/FindingCard'
import { FindingTag } from '../findings/FindingTag'
import type { BenchFindingsStatus } from '../findings/useBenchFindings'
import { useSelectedFinding } from '../findings/useRobotFindings'
import { compareNames } from '../windows/benchNameOrder'
import { useHeaderPopover, type HeaderPopover } from './useHeaderPopover'
import './benchHeader.css'

export interface BenchFindingsChipProps {
  projectId: string
  /** The bench's open findings (`useBenchFindings().findings`). */
  findings: readonly Finding[]
  /** How the findings read stands (absent is `ready`): `unavailable` is said, with Retry. */
  status?: BenchFindingsStatus
  /** The shell's finding hand-off: a finding id opens the list on that card. */
  openOn?: string | null
  /** Moves with every hand-off, so the same finding handed over again opens the list again. */
  openSeq?: number
  onJump: (findingId: string) => void
  /** A card changed a finding's status, or Retry was pressed: the screen reads the findings again. */
  onChanged: () => void
}

/** The handed-over finding the bench's list does not hold, as its read by id stands. */
type CitedFinding = { kind: 'pending' } | { kind: 'failed' } | { kind: 'found'; finding: Finding }

interface RowProps {
  projectId: string
  finding: Finding
  expanded: boolean
  onJump: (findingId: string) => void
  onChanged: () => void
}

/** How long the read by id waits for the bench's own list (it may hold the finding) before it
 *  reads anyway: a list that never loads (the workspace is offline) never holds the dialog. */
const CITED_WAIT_MS = 3000

/** True once `key` has been waited on for `CITED_WAIT_MS` while `waiting` held. */
function useWaitedOut(key: string | null, waiting: boolean): boolean {
  const [done, setDone] = useState<string | null>(null)
  useEffect(() => {
    if (key === null || !waiting) return
    const timer = setTimeout(() => setDone(key), CITED_WAIT_MS)
    return () => clearTimeout(timer)
  }, [key, waiting])
  return key !== null && done === key
}

/**
 * The finding the list was asked to open on, read by id when the bench's own list does not hold
 * it. Nothing is read while that list is still loading (it may hold the finding), for at most
 * `CITED_WAIT_MS`; what the person may see of it is the server's rule (`GET /findings/{id}`).
 */
function useCitedFinding(
  projectId: string,
  wanted: string | null,
  findings: readonly Finding[],
  listSettled: boolean
): CitedFinding | null {
  const absent = wanted !== null && !findings.some((finding) => finding.id === wanted)
  const waited = useWaitedOut(absent ? wanted : null, !listSettled)
  const asked = absent && (listSettled || waited) ? wanted : null
  const { finding, failed } = useSelectedFinding(projectId, asked)
  if (!absent) return null
  if (finding !== null) return { kind: 'found', finding }
  return failed ? { kind: 'failed' } : { kind: 'pending' }
}

/** A tag jump asked from outside the bench (SOL's finding chip) closes the list, as a tag in the
 *  list does. A jump asked before this chip was drawn closes nothing. */
function useCloseOnOutsideJump(close: (refocus?: boolean) => void): void {
  const seq = useBenchFindingFocusStore((state) => state.jump?.seq ?? 0)
  const seen = useRef(seq)
  useEffect(() => {
    const newer = seq > seen.current
    seen.current = seq
    if (newer) close(false)
  }, [seq, close])
}

function FindingRow({
  projectId,
  finding,
  expanded,
  onJump,
  onChanged
}: RowProps): React.JSX.Element {
  return (
    <li className="bench-findings-chip__row">
      <FindingTag findingId={finding.id} onJump={onJump} />
      <FindingCard
        key={expanded ? 'expanded' : 'folded'}
        projectId={projectId}
        finding={finding}
        defaultOpen={expanded}
        surface="bench"
        onChanged={onChanged}
      />
    </li>
  )
}

/** The line under the title while the cited finding is read, or when it cannot be. */
function CitedLine({ cited }: { cited: CitedFinding | null }): React.JSX.Element | null {
  if (cited === null || cited.kind === 'found') return null
  const failed = cited.kind === 'failed'
  return (
    <p
      className="bench-findings-chip__note"
      role={failed ? 'alert' : 'status'}
      data-tone={failed ? 'error' : undefined}
    >
      {failed ? BENCH_COPY.findings.notFound : BENCH_COPY.findings.opening}
    </p>
  )
}

/** In the chip's place after a failed findings read: the bench does not know its findings. */
function FailedRead({ onRetry }: { onRetry: () => void }): React.JSX.Element {
  return (
    <>
      <span className="bench-findings-chip__failed" role="alert">
        {BENCH_COPY.findings.unavailable}
      </span>
      <button type="button" className="bench-header__link" onClick={onRetry}>
        {BENCH_COPY.header.retry}
      </button>
    </>
  )
}

interface ListProps extends Omit<RowProps, 'finding' | 'expanded'> {
  panel: HeaderPopover['panel']
  findings: readonly Finding[]
  cited: CitedFinding | null
  /** The finding whose card is open, else null. */
  expanded: string | null
}

/** The dialog named `Findings`: the cited finding first, then the bench's own. */
function FindingsList({ panel, findings, cited, expanded, ...row }: ListProps): React.JSX.Element {
  const titleId = useId()
  const tags = useBenchFindingFocusStore((state) => state.tags)
  // In tag order (time order, Appendix B); a finding with no tag yet keeps the read's order, last.
  const ordered = [...findings].sort((a, b) => {
    const [x, y] = [tags.get(a.id), tags.get(b.id)]
    if (x === undefined || y === undefined) return Number(x === undefined) - Number(y === undefined)
    return compareNames(x, y)
  })
  return (
    <div ref={panel} className="bench-findings-chip__list" role="dialog" aria-labelledby={titleId}>
      <h2 id={titleId} className="bench-findings-chip__title">
        {BENCH_COPY.findings.listTitle}
      </h2>
      <CitedLine cited={cited} />
      <ul className="bench-findings-chip__rows">
        {cited?.kind === 'found' && <FindingRow {...row} finding={cited.finding} expanded />}
        {ordered.map((finding) => (
          <FindingRow
            key={finding.id}
            {...row}
            finding={finding}
            expanded={finding.id === expanded}
          />
        ))}
      </ul>
    </div>
  )
}

interface Handoff {
  openOn: string | null
  openSeq: number
}

interface FindingsList {
  popover: HeaderPopover
  expanded: string | null
  toggle: () => void
}

/** The list and the card it is open on. A hand-off opens it on that card; `openSeq` moving
 *  opens it again for the same finding. Pressing the chip opens it with every card folded. */
function useFindingsList({ openOn = null, openSeq = 0 }: BenchFindingsChipProps): FindingsList {
  const popover = useHeaderPopover()
  const { open, panel, show } = popover
  const [expanded, setExpanded] = useState<string | null>(openOn)
  // A hand-off (a new `openOn` or `openSeq`, the first render's included) opens the list on its
  // card: adjusted while rendering, not in an effect.
  const [handed, setHanded] = useState<Handoff | null>(null)
  if (handed === null || handed.openOn !== openOn || handed.openSeq !== openSeq) {
    setHanded({ openOn, openSeq })
    if (openOn !== null) {
      setExpanded(openOn)
      show()
    }
  }
  useEffect(() => {
    if (open) panel.current?.querySelector<HTMLElement>('button')?.focus()
  }, [open, panel])
  useCloseOnOutsideJump(popover.close)
  const toggle = (): void => {
    setExpanded(null)
    popover.toggle()
  }
  return { popover, expanded, toggle }
}

export function BenchFindingsChip(props: BenchFindingsChipProps): React.JSX.Element | null {
  const { projectId, findings, status } = props
  const { popover, expanded, toggle } = useFindingsList(props)
  const { open, close, trigger, panel } = popover
  const cited = useCitedFinding(projectId, open ? expanded : null, findings, status !== 'loading')
  const failed = status === 'unavailable'
  if (findings.length === 0 && !failed && cited === null) return null
  const jump = (findingId: string): void => {
    close(false)
    props.onJump(findingId)
  }
  return (
    <div className="bench-findings-chip">
      {findings.length > 0 && (
        <button
          ref={trigger}
          type="button"
          className="bench-findings-chip__button"
          aria-expanded={open}
          aria-haspopup="dialog"
          onClick={toggle}
        >
          {BENCH_COPY.findings.chip(findings.length)}
        </button>
      )}
      {failed && <FailedRead onRetry={props.onChanged} />}
      {open && (
        <FindingsList
          panel={panel}
          projectId={projectId}
          findings={findings}
          cited={cited}
          expanded={expanded}
          onJump={jump}
          onChanged={props.onChanged}
        />
      )}
    </div>
  )
}
