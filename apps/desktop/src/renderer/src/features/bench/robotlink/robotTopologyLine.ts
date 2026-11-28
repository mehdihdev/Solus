/**
 * Topology's lines for a robot computer (SOLUSDEV-330 P10, spec 1.9, 1.10, 1.19; decision 41,
 * 10.4 and 10.8). A robot computer is a row of an SSH brain the viewer sees (`brain_id` set,
 * `device_ref` `ssh:<fp>`, carrier UDP or SSH). Its line gathers the rows of its brain (that ref
 * as `brain_id` or `source`): rates summed, lost from the summed counts, the carrier of the
 * busiest row and why it fell back, late and refused when not 0, the delay the server measured;
 * the video line names the encoders and the CPU its live streams reported. Rows relayed through
 * it (`via_brain_id`) are drawn under it. Pure and measuring nothing: the server's rows in,
 * words out, and a viewer reads only what the server sent them (decision 17). Every name from a
 * robot computer is rendered as React text only.
 */
import { BENCH_COPY } from '../benchCopy.constants'
import type { SessionLink, SessionLinkStatus, SessionStream } from '../benchScreen.types'
import { groupClocksLine } from '../data/benchClockWords'
import type { BenchLinkRow } from '../data/benchLinkRows'
import { ROBOT_LINK_COPY } from './robotLinkCopy.constants'

const COPY = ROBOT_LINK_COPY.topology
const SSH_REF = 'ssh:'
/** A rate from this many hertz reads whole, below it one decimal (as the bench's `hz`). */
const WHOLE_HZ_FROM = 10
const MAX_ENCODERS = 4

export interface RobotRelayedLine {
  key: string
  status: SessionLinkStatus
  line: string
  error: string | null
}

export interface RobotComputerLine {
  key: string
  /** The computer's name as the server labelled it (data: React text only). */
  label: string
  status: SessionLinkStatus
  line: string
  video: string | null
  error: string | null
  relayed: RobotRelayedLine[]
  clocks: string
}

export interface RobotComputerLines {
  computers: RobotComputerLine[]
  /** The rows no computer line took, in their order, for the window's other groups. */
  rest: BenchLinkRow[]
}

const isComputerRow = ({ link }: BenchLinkRow): boolean =>
  link.brain_id !== null &&
  (link.device_ref?.startsWith(SSH_REF) ?? false) &&
  (link.carrier === 'udp' || link.carrier === 'ssh')

const rateFigure = (rate: number): number =>
  rate >= WHOLE_HZ_FROM ? Math.round(rate) : Math.round(rate * 10) / 10

const sum = (values: readonly number[]): number => values.reduce((total, n) => total + n, 0)

const twoPlaces = (pct: number): number => Math.round(100 * pct) / 100

/** Lost from the summed counts of the rows that count drops; else the server's `lost_pct` of the
 *  rows that carry one, weighed by their packets; null when no row says. */
function lostPct(links: readonly SessionLink[]): number | null {
  const counted = links.filter((link) => link.dropped !== null)
  if (counted.length > 0) {
    const dropped = sum(counted.map((link) => link.dropped ?? 0))
    const total = dropped + sum(counted.map((link) => link.packets))
    return total === 0 ? 0 : twoPlaces((100 * dropped) / total)
  }
  const told = links.filter((link) => link.lost_pct !== null)
  if (told.length === 0) return null
  const packets = sum(told.map((link) => link.packets))
  if (packets === 0) return twoPlaces(Math.max(...told.map((link) => link.lost_pct ?? 0)))
  return twoPlaces(sum(told.map((link) => (link.lost_pct ?? 0) * link.packets)) / packets)
}

/** `{name}: {carrier} {rate} Hz · {lost}% lost`; `drops not counted` for an unknown loss. */
function healthLine(name: string, links: readonly SessionLink[]): string {
  const busiest = links.reduce((top, link) => (link.packets > top.packets ? link : top))
  const carrier = busiest.carrier === 'udp' ? COPY.carrier.udp : COPY.carrier.ssh
  const rates = links.flatMap((link) => (link.rate_hz === null ? [] : [link.rate_hz]))
  const rate = rates.length === 0 ? null : rateFigure(sum(rates))
  return COPY.line(name, carrier, rate, lostPct(links))
}

function suffixes(links: readonly SessionLink[], busiest: SessionLink): string[] {
  const reason = busiest.facts?.fallback_reason ?? null
  const delay = busiest.delay_ms
  return [
    reason === null ? '' : COPY.fallback[reason],
    COPY.late(sum(links.map((link) => link.facts?.late ?? 0))),
    COPY.refused(sum(links.map((link) => link.facts?.rejected ?? 0))),
    delay === null ? '' : `· ${BENCH_COPY.topology.delay(delay, busiest.clock?.state === 'host')}`
  ].filter((part) => part !== '')
}

function videoLine(head: SessionLink, streams: readonly SessionStream[]): string | null {
  const encoders = (head.facts?.encoders ?? []).slice(0, MAX_ENCODERS)
  if (encoders.length === 0) return null
  const cpus = streams.flatMap((stream) =>
    stream.status === 'live' &&
    stream.facts?.brain_id === head.brain_id &&
    stream.facts.encoder_cpu_pct !== null
      ? [stream.facts.encoder_cpu_pct]
      : []
  )
  const video = COPY.video(encoders)
  return cpus.length === 0 ? video : `${video} ${COPY.cpu(Math.round(sum(cpus)))}`
}

function relayedLine(row: BenchLinkRow): RobotRelayedLine {
  const { link } = row
  return {
    key: `${row.sessionId}:${link.source}`,
    status: link.status,
    line: healthLine(link.label ?? link.device_ref ?? link.source, [link]),
    error: link.facts?.error ?? null
  }
}

function computerLine(
  head: SessionLink,
  own: readonly BenchLinkRow[],
  via: readonly BenchLinkRow[],
  streams: readonly SessionStream[]
): RobotComputerLine {
  const links = own.map((row) => row.link)
  const busiest = links.reduce((top, link) => (link.packets > top.packets ? link : top))
  const name = head.label ?? head.device_ref ?? head.source
  return {
    key: `robot:${head.brain_id}`,
    label: name,
    status: busiest.status,
    line: [healthLine(name, links), ...suffixes(links, busiest)].join(' '),
    video: videoLine(head, streams),
    error: links.find((link) => link.facts?.error)?.facts?.error ?? null,
    relayed: via.map(relayedLine),
    clocks: groupClocksLine([...links, ...via.map((row) => row.link)])
  }
}

/** The robot computers' lines, in the order of their first row, and the rows they left. */
export function robotComputerLines(
  links: readonly BenchLinkRow[],
  streams: readonly SessionStream[] = []
): RobotComputerLines {
  const heads = links.filter(isComputerRow).map((row) => row.link)
  const firsts = heads.filter(
    (head, i) => heads.findIndex((h) => h.brain_id === head.brain_id) === i
  )
  const taken = new Set<BenchLinkRow>()
  const computers = firsts.map((head) => {
    const own = links.filter(
      ({ link }) => link.brain_id === head.brain_id || link.source === head.device_ref
    )
    const via = links.filter(({ link }) => link.facts?.via_brain_id === head.brain_id)
    for (const row of [...own, ...via]) taken.add(row)
    return computerLine(head, own, via, streams)
  })
  return { computers, rest: links.filter((row) => !taken.has(row)) }
}
