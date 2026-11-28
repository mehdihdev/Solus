/**
 * The Data check window (live-bench.md §6, "Data check"): the chips of `benchDataCheckModel`, the
 * no-reference sentence, the before-anything line, under "Cannot be checked yet" every unmet need
 * (Guide the need's sentence, Expert the terse form), and at most one quiet line saying actuator
 * checks don't apply to cameras (or lidars). Checks, links, findings and the parts' kinds come in
 * as props: the window reads nothing and judges nothing.
 */
import { useId, type JSX } from 'react'
import type { Finding } from '../../../lib/api/findings'
import { useSettingsStore, type SolMode } from '../../../store/settingsStore'
import { BENCH_COPY } from '../benchCopy.constants'
import type { BenchSpan, SessionLink, WindowKind } from '../benchScreen.types'
import type { PartCheck } from '../data/benchChecksApi'
import { FindingTag } from '../findings/FindingTag'
import { BenchWindowFrame } from '../windows/BenchWindowFrame'
import {
  anyReference,
  dataCheckChips,
  setAsideLine,
  unmetLines,
  type DataCheckChip
} from './benchDataCheckModel'
import './benchPanels.css'

const COPY = BENCH_COPY.datacheck
const NO_PART_KINDS: ReadonlyMap<string, WindowKind> = new Map()

export interface DataCheckWindowProps {
  /** The checks of the parts on the bench, from the session checks read. */
  checks: readonly PartCheck[]
  /** True once a part on the bench has been assessed. */
  assessed: boolean
  /** True when no assessment is held because the checks read failed. */
  failed?: boolean
  /** False while the findings read is pending or failed: no `Rate steady`. */
  findingsKnown?: boolean
  links: readonly SessionLink[]
  /** The open findings on the bench's parts. */
  findings: readonly Finding[]
  /** Each bench part's derived window kind, for the set-aside line; absent, no line. */
  partKinds?: ReadonlyMap<string, WindowKind>
  span: BenchSpan
  enteredAt?: number
  mountedAt?: number
  onJump?: (findingId: string) => void
}

function Chip({
  chip,
  onJump
}: {
  chip: DataCheckChip
  onJump?: (id: string) => void
}): JSX.Element {
  return (
    <li className="bench-chip" data-look={chip.look}>
      {chip.label}
      {chip.findingId && <FindingTag findingId={chip.findingId} onJump={onJump} />}
    </li>
  )
}

function UnmetNeeds({
  lines,
  mode
}: {
  lines: readonly string[]
  mode: SolMode
}): JSX.Element | null {
  const headingId = useId()
  if (lines.length === 0) return null
  return (
    <>
      <p id={headingId} className="bench-check__heading">
        {COPY.cannotHeading}
      </p>
      <ul className="bench-check__needs" data-mode={mode} aria-labelledby={headingId}>
        {lines.map((line) => (
          <li key={line}>{line}</li>
        ))}
      </ul>
    </>
  )
}

function CheckBody(props: DataCheckWindowProps): JSX.Element {
  const { checks, links, findings, onJump } = props
  const mode = useSettingsStore((state) => state.solMode)
  if (!props.assessed)
    return <p className="bench-check__line">{props.failed ? COPY.readFailed : COPY.nothingYet}</p>
  const aside = setAsideLine(checks, props.partKinds ?? NO_PART_KINDS)
  return (
    <>
      <ul className="bench-chips">
        {dataCheckChips(checks, links, findings, props.findingsKnown).map((chip) => (
          <Chip key={chip.key} chip={chip} onJump={onJump} />
        ))}
      </ul>
      {!anyReference(checks) && <p className="bench-check__line">{COPY.noReferenceSentence}</p>}
      <UnmetNeeds lines={unmetLines(checks, mode)} mode={mode} />
      {aside && <p className="bench-check__line">{aside}</p>}
    </>
  )
}

export function DataCheckWindow(props: DataCheckWindowProps): JSX.Element {
  return (
    <BenchWindowFrame
      kind="datacheck"
      title={BENCH_COPY.window.titles.datacheck}
      span={props.span}
      partIds={[]}
      findingIds={[]}
      enteredAt={props.enteredAt}
      mountedAt={props.mountedAt}
    >
      <CheckBody {...props} />
    </BenchWindowFrame>
  )
}
