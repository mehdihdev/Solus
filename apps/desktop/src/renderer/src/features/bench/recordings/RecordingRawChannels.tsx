/**
 * Raw channels in a recording (SOLUSDEV-330 P6; spec 1.19 "Raw channels rows", "[Map] only shows
 * SOL's card"; live-bench.md §6), span 4. A row for every channel of the topics read with no part,
 * whatever its kind, in the stored order (by device id): the channel in mono, `type · rate` and
 * `No part`. A row SOL has parked a `bench.map_channel` card for carries the accent and `[Map]`,
 * which shows that card and sends nothing; every other row has `[View raw]`, which scrolls the
 * timeline to the device's raw row (a raw row has no plot of its own to open). A channel with no
 * raw row (no overview rows: a camera, a lidar) has it disabled. Names are React text only.
 */
import { useMemo, type JSX, type RefObject } from 'react'
import { useSolChatStore } from '../../sol/solChatStore'
import { BENCH_COPY } from '../benchCopy.constants'
import type { RecordedGroup } from '../sessions/recordedSessionModel'
import { BenchWindowFrame } from '../windows/BenchWindowFrame'
import type { RecordingChannel, RecordingTopics } from './recordingApi'
import { findMapCard, showMapCard, type ParkedMapCard } from './recordingActions'
import '../windows/benchWindows.css'

const RAW = BENCH_COPY.recording.raw
/** Under this many messages a channel has no rate worth saying. */
const MIN_RATED_MESSAGES = 2
/** Under this rate one decimal is kept (`2.5 Hz`); above it, whole hertz (`30 Hz`). */
const WHOLE_HZ_FROM = 10

export interface RecordingRawChannelsProps {
  projectId: string
  topics: RecordingTopics
  /** The session view's timeline rows: a raw row is `partId === null` for its device. */
  groups: readonly RecordedGroup[]
  timeline: RefObject<HTMLElement | null>
  stale?: boolean
}

/** The rate as the row says it, rounded; none under two messages. */
function shownRate(channel: RecordingChannel): number | null {
  const { rateHz, count } = channel
  if (rateHz === null || count < MIN_RATED_MESSAGES || !Number.isFinite(rateHz)) return null
  return rateHz < WHOLE_HZ_FROM ? Math.round(rateHz * 10) / 10 : Math.round(rateHz)
}

/** The timeline's raw rows, by device id, as `data-row` keys. */
function rawRowKeys(groups: readonly RecordedGroup[]): ReadonlyMap<string, string> {
  const rows = groups.flatMap((g) => g.rows).filter((row) => row.partId === null)
  return new Map(rows.map((row) => [row.deviceId, row.key]))
}

function scrollToRow(timeline: HTMLElement | null, key: string): void {
  const rows = timeline?.querySelectorAll<HTMLElement>('[data-row]') ?? []
  const row = [...rows].find((el) => el.getAttribute('data-row') === key)
  row?.scrollIntoView?.({ block: 'nearest' })
}

interface RowProps {
  channel: RecordingChannel
  card: ParkedMapCard | null
  rowKey: string | undefined
  onViewRaw: (key: string) => void
}

function RowAction({ card, rowKey, onViewRaw }: Omit<RowProps, 'channel'>): JSX.Element {
  if (card !== null) {
    return (
      <button
        type="button"
        className="recording-raw__map interactive"
        onClick={() => showMapCard(card)}
      >
        {RAW.map}
      </button>
    )
  }
  return (
    <button
      type="button"
      className="recording-raw__view"
      disabled={rowKey === undefined}
      title={rowKey === undefined ? RAW.noSeries : undefined}
      onClick={() => rowKey !== undefined && onViewRaw(rowKey)}
    >
      {RAW.viewRaw}
    </button>
  )
}

function RawRow({ channel, card, rowKey, onViewRaw }: RowProps): JSX.Element {
  const marked = card !== null
  return (
    <li
      className={marked ? 'recording-raw__row recording-raw__row--card' : 'recording-raw__row'}
      data-device={channel.deviceId}
    >
      <span className="recording-raw__name font-mono" title={channel.deviceId}>
        {channel.deviceId}
      </span>
      <span className="recording-raw__type">{RAW.typeRate(channel.type, shownRate(channel))}</span>
      <span className="recording-raw__verdict">{RAW.noPart}</span>
      <RowAction card={card} rowKey={rowKey} onViewRaw={onViewRaw} />
    </li>
  )
}

export function RecordingRawChannels(props: RecordingRawChannelsProps): JSX.Element | null {
  const { projectId, topics, groups, timeline, stale = false } = props
  // Read only: the project's own SOL session, for the cards SOL parked.
  const session = useSolChatStore((s) => s.sessions[projectId])
  const channels = useMemo(() => topics.channels.filter((c) => c.partId === null), [topics])
  const keys = useMemo(() => rawRowKeys(groups), [groups])
  const cards = useMemo(() => {
    const view = { sessions: session ? { [projectId]: session } : {} }
    return new Map(channels.map((c) => [c.deviceId, findMapCard(view, projectId, c.deviceId)]))
  }, [channels, session, projectId])
  if (channels.length === 0) return null
  return (
    <BenchWindowFrame
      kind="raw"
      title={RAW.title(channels.length)}
      span={4}
      partIds={[]}
      findingIds={[]}
    >
      <ul className="recording-raw" data-stale={stale ? '' : undefined}>
        {channels.map((channel) => (
          <RawRow
            key={channel.deviceId}
            channel={channel}
            card={cards.get(channel.deviceId) ?? null}
            rowKey={keys.get(channel.deviceId)}
            onViewRaw={(key) => scrollToRow(timeline.current, key)}
          />
        ))}
      </ul>
    </BenchWindowFrame>
  )
}
