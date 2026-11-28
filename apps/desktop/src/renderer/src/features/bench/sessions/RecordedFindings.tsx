/**
 * The session view's findings (spec 1.15 V1 to V3; live-bench.md §11a): `Findings · N`, then one
 * row a finding in the order of its first occurrence: its tag (from the view's own focus store), a
 * button with its time in `--err` mono, its title and the write-up's one sentence about it. Every
 * time counts from `summary.started_at`. Headlines and lines are React text only.
 */
import type { CSSProperties, JSX } from 'react'
import { BENCH_COPY } from '../benchCopy.constants'
import { FindingTag } from '../findings/FindingTag'
import type { RunFindingRecord, WriteUpLine } from '../runs/runsApi'
import {
  LIST_STYLE,
  orderedFindings,
  recordedFindingTimes,
  sessionTimeWords
} from './recordedFindingOrder'
import './recordedSession.css'

export interface RecordedFindingsProps {
  /** The run's findings, as the visible manifest lists them. */
  findings: readonly RunFindingRecord[]
  startedAt: string
  spanMs: number
  /** The write-up's `findings` block. */
  lines: readonly WriteUpLine[]
  onJump: (findingId: string) => void
}

const ROW_STYLE: CSSProperties = { display: 'flex', alignItems: 'baseline', gap: 6 }

const titleOf = (finding: RunFindingRecord): string =>
  finding.headline ?? finding.rule_id.replaceAll('_', ' ')

interface FindingRowProps {
  finding: RunFindingRecord
  startedAt: string
  spanMs: number
  sentence: string | undefined
  onJump: (findingId: string) => void
}

function FindingRow({
  finding,
  startedAt,
  spanMs,
  sentence,
  onJump
}: FindingRowProps): JSX.Element {
  const times = recordedFindingTimes(finding, startedAt)
  const title = titleOf(finding)
  return (
    <li style={ROW_STYLE} data-finding={finding.finding_id}>
      <FindingTag findingId={finding.finding_id} onJump={onJump} />
      <button
        type="button"
        className="recorded-session__finding"
        onClick={() => onJump(finding.finding_id)}
      >
        <span className="recorded-session__time">
          {sessionTimeWords(times?.fromMs ?? null, times?.toMs ?? null, spanMs)}
        </span>
        <span>{title}</span>
        {sentence !== undefined && sentence !== title && (
          <span className="recorded-session__sub">{sentence}</span>
        )}
      </button>
    </li>
  )
}

export function RecordedFindings(props: RecordedFindingsProps): JSX.Element {
  const { findings, startedAt, spanMs, lines, onJump } = props
  const label = BENCH_COPY.session.findings(findings.length)
  const sentenceOf = (id: string): string | undefined =>
    lines.find((l) => l.finding_id === id)?.text
  return (
    <section className="recorded-session__block" aria-label={label}>
      <h3 className="recorded-session__title">
        {label}
        {findings.length > 0 && (
          <>
            {' · '}
            <span className="recorded-session__sub">{BENCH_COPY.session.clickToJump}</span>
          </>
        )}
      </h3>
      {findings.length === 0 ? (
        <p className="recorded-session__sub">{BENCH_COPY.session.noFindings}</p>
      ) : (
        <ul style={LIST_STYLE}>
          {orderedFindings(findings, startedAt).map((f) => (
            <FindingRow
              key={f.finding_id}
              finding={f}
              startedAt={startedAt}
              spanMs={spanMs}
              sentence={sentenceOf(f.finding_id)}
              onJump={onJump}
            />
          ))}
        </ul>
      )}
    </section>
  )
}
