/**
 * The Topology window (live-bench.md §6, "Topology"): the sessions' link rows, grouped by whose
 * computer carries them. A row whose `label` is set (the host computer the graph names for a
 * host-stamped link) sits under that label, labelled groups first in row order; every other row
 * under `This computer`, `A teammate's computer` or `Simulator`. Each row has a dot, its name (the
 * device headline when this person's machine knows it, else the device ref), the health and delay
 * the server measured, the chain of a link that carries exactly one part, and the stale line; each
 * group ends with its clocks line.
 */
import { useId, type JSX } from 'react'
import { useDeviceStore } from '../../hardware/deviceStore'
import { BENCH_COPY } from '../benchCopy.constants'
import type { BenchPart, BenchSpan, SessionLink, SessionStream } from '../benchScreen.types'
import { groupClocksLine } from '../data/benchClockWords'
import type { BenchLinkRow } from '../data/benchLinkRows'
import { robotComputerLines, type RobotComputerLine } from '../robotlink/robotTopologyLine'
import { BenchWindowFrame } from '../windows/BenchWindowFrame'
import { useWindowClock } from '../windows/benchWindowData'
import { linkCarries } from './benchPanelRows'
import './benchPanels.css'

const COPY = BENCH_COPY.topology

type LinkGroup = 'mine' | 'teammate' | 'sim'
const GROUP_ORDER: readonly LinkGroup[] = ['mine', 'teammate', 'sim']

interface DrawnGroup {
  key: string
  label: string
  rows: BenchLinkRow[]
}

export interface TopologyWindowProps {
  links: readonly BenchLinkRow[]
  /** The parts on the bench, for the chain of a link that carries one. */
  parts: readonly BenchPart[]
  span: BenchSpan
  enteredAt?: number
  mountedAt?: number
  /** The sessions' stream rows, for the encoder CPU a robot computer reported (P10). */
  streams?: readonly SessionStream[]
}

const groupOf = (row: BenchLinkRow): LinkGroup => {
  if (row.link.carrier === 'sim') return 'sim'
  return row.mine ? 'mine' : 'teammate'
}

/** The headline this person's machine knows for its own link, else null. */
function useOwnHeadline(row: BenchLinkRow): string | null {
  const ref = row.mine ? row.link.device_ref : null
  const headline = useDeviceStore(
    (state) => state.devices.find((device) => ref !== null && device.device_ref === ref)?.headline
  )
  return headline || null
}

function staleLine(link: SessionLink, now: number): string | null {
  if (link.status !== 'stale') return null
  const at = link.last_at === null ? Number.NaN : Date.parse(link.last_at)
  return Number.isFinite(at) ? BENCH_COPY.window.lastData(now - at) : BENCH_COPY.window.noData
}

interface LinkRowProps {
  row: BenchLinkRow
  group: string
  parts: readonly BenchPart[]
  now: number
}

function LinkRowView({ row, group, parts, now }: LinkRowProps): JSX.Element {
  const { link } = row
  const headline = useOwnHeadline(row)
  const name = headline ?? link.device_ref ?? link.source
  const carried = parts.filter((p) => linkCarries(link, p.view))
  const stale = staleLine(link, now)
  return (
    <li className="bench-link">
      <span className="bench-link__dot" data-status={link.status} aria-hidden="true" />
      <span className={headline ? 'bench-link__name' : 'bench-link__name bench-link__name--ref'}>
        {name}
      </span>
      <span className="bench-link__health">
        {COPY.health(
          link.carrier,
          link.rate_hz,
          link.dropped,
          link.lost_pct,
          link.delay_ms,
          link.clock?.state === 'host'
        )}
      </span>
      {carried.length === 1 && (
        <span className="bench-link__line">{COPY.chain([group, name, carried[0].view.name])}</span>
      )}
      {stale && <span className="bench-link__line">{stale}</span>}
    </li>
  )
}

const GROUP_LABEL: Record<LinkGroup, string> = {
  mine: COPY.mine,
  teammate: COPY.teammate,
  sim: COPY.sim
}

/** Labelled groups first, in row order, then this computer, a teammate's, the simulator. */
function drawnGroups(links: readonly BenchLinkRow[]): DrawnGroup[] {
  const labels = [...new Set(links.flatMap((row) => (row.link.label ? [row.link.label] : [])))]
  const labelled = labels.map((label) => ({
    key: `label:${label}`,
    label,
    rows: links.filter((row) => row.link.label === label)
  }))
  const unlabelled = links.filter((row) => !row.link.label)
  const plain = GROUP_ORDER.map((group) => ({
    key: group,
    label: GROUP_LABEL[group],
    rows: unlabelled.filter((row) => groupOf(row) === group)
  }))
  return [...labelled, ...plain].filter((group) => group.rows.length > 0)
}

interface GroupProps {
  label: string
  rows: readonly BenchLinkRow[]
  parts: readonly BenchPart[]
  now: number
}

function LinkGroupView({ label, rows, parts, now }: GroupProps): JSX.Element {
  const headingId = useId()
  return (
    <li className="bench-links__group">
      <p id={headingId} className="bench-links__heading">
        {label}
      </p>
      <ul className="bench-links" aria-labelledby={headingId}>
        {rows.map((row) => (
          <LinkRowView
            key={`${row.sessionId}:${row.link.source}`}
            row={row}
            group={label}
            parts={parts}
            now={now}
          />
        ))}
      </ul>
      <span className="bench-link__line">{groupClocksLine(rows.map((row) => row.link))}</span>
    </li>
  )
}

/** A robot computer (P10): its line, video line and error, the rows relayed through it, clocks. */
function RobotComputerView({ computer }: { computer: RobotComputerLine }): JSX.Element {
  return (
    <li className="bench-links__group">
      <ul className="bench-links" aria-label={computer.label}>
        <li className="bench-link">
          <span className="bench-link__dot" data-status={computer.status} aria-hidden="true" />
          <span className="bench-link__health bench-robot__line">{computer.line}</span>
          {computer.video && <span className="bench-link__line">{computer.video}</span>}
          {computer.error && <span className="bench-link__line">{computer.error}</span>}
        </li>
        {computer.relayed.map((via) => (
          <li key={via.key} className="bench-link bench-robot__via">
            <span className="bench-link__dot" data-status={via.status} aria-hidden="true" />
            <span className="bench-link__health">{via.line}</span>
            {via.error && <span className="bench-link__line">{via.error}</span>}
          </li>
        ))}
      </ul>
      <span className="bench-link__line">{computer.clocks}</span>
    </li>
  )
}

export function TopologyWindow(props: TopologyWindowProps): JSX.Element {
  const { links, parts, span, enteredAt, mountedAt, streams } = props
  const now = useWindowClock()
  const robots = robotComputerLines(links, streams)
  const groups = drawnGroups(robots.rest)
  return (
    <BenchWindowFrame
      kind="topology"
      title={BENCH_COPY.window.titles.topology}
      span={span}
      partIds={[]}
      findingIds={[]}
      enteredAt={enteredAt}
      mountedAt={mountedAt}
    >
      <ul className="bench-links">
        {robots.computers.map((computer) => (
          <RobotComputerView key={computer.key} computer={computer} />
        ))}
        {groups.map(({ key, label, rows }) => (
          <LinkGroupView key={key} label={label} rows={rows} parts={parts} now={now} />
        ))}
      </ul>
    </BenchWindowFrame>
  )
}
