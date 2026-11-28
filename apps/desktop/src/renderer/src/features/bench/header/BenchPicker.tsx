/**
 * The header's picker (live-bench.md §3, §4): its label is `benchLabel`; it opens a list with one
 * row per item on the bench, each with its status ring and word over the part views' status (the
 * one status source; nothing here compares a value). A part whose data stopped reads
 * `Not connected` from the ring's freshness the screen passes. A robot row whose parts differ reads
 * `5 of 6 connected` and opens to its parts. Choosing a row asks the screen to show its windows;
 * `Take off the bench` asks it to take the item or the part off. A robot "Show on Live Bench" kept
 * on the bench that no open session carries has `[Connect]` (8.4). Every name is React text.
 */
import { useEffect, useId, useState } from 'react'
import { Button } from '../../../components/ui/Button'
import { Icons } from '../../../components/ui/icons.constants'
import type { Finding } from '../../../lib/api/findings'
import type { BenchSession } from '../../../lib/api/resources'
import { statusLabel, type PartStatus } from '../../hardware/partStatus'
import { BENCH_COPY } from '../benchCopy.constants'
import type { BenchItem, BenchPart, PartView } from '../benchScreen.types'
import { connectionOpen, sessionCarries } from '../data/benchSessionStart'
import { benchLabel, cadItemName, itemStatus } from '../layout/benchBoardModel'
import { TWIN_COPY } from '../twin/twinCopy.constants'
import { inPartOrder } from '../windows/benchNameOrder'
import { useWindowClock } from '../windows/benchWindowData'
import { FindingTagStrip } from '../windows/FindingTagStrip'
import { useHeaderPopover, type HeaderPopover } from './useHeaderPopover'
import './benchHeader.css'
import '../windows/benchWindows.css'

export interface BenchPickerProps {
  items: readonly BenchItem[]
  /** The screen's one part-views read: the label's names. */
  views: readonly PartView[]
  /** `benchParts(...).parts`: what each row reaches, with its status. */
  parts: readonly BenchPart[]
  sessions?: readonly BenchSession[]
  /**
   * False until the part views (and the sessions) are known, or after a first read that failed:
   * the header then draws no picker, so no row reads `No longer available` for want of a view.
   */
  loaded?: boolean
  /** The open findings naming each part (`useBenchFindings().byPart`): a row's tags. */
  findingsByPart: ReadonlyMap<string, readonly Pick<Finding, 'id'>[]>
  /**
   * The parts whose data arrived and then stopped (the ring's own freshness, as the greyed
   * window reads it): each reads `Not connected`, whatever its connection still says. A part
   * that never sent data is not one of them.
   */
  stalePartIds?: ReadonlySet<string>
  now?: number
  onChoose: (partIds: string[]) => void
  onTakeOff: (item: BenchItem) => void
  onTakeOffPart: (partId: string) => void
  onJump?: (findingId: string) => void
  /** The twin read's CAD node names: a `cad` row's name (the twin's meta word until named). */
  cadNames?: ReadonlyMap<string, string>
  /** A kept robot's `[Connect]` (`useBenchAdd().connect`); no button is drawn without it. */
  onConnect?: (item: BenchItem) => void
}

interface PickerPartRow {
  partId: string
  name: string
  status: PartStatus
  word: string
  note: string | null
}

interface PickerItemRow {
  item: BenchItem
  name: string
  status: PartStatus | null
  word: string | null
  note: string | null
  partIds: string[]
  /** A row of several parts opens to them. */
  parts: PickerPartRow[]
  /** A robot kept on the bench as Not connected: its row has `[Connect]` (8.4). */
  connectable?: boolean
}

interface RowActions {
  findingsByPart: BenchPickerProps['findingsByPart']
  choose: (partIds: string[]) => void
  takeOff: (item: BenchItem) => void
  takeOffPart: (partId: string) => void
  jump: (findingId: string) => void
  connect?: (item: BenchItem) => void
}

const NO_STALE: ReadonlySet<string> = new Set()
const NO_CAD_NAMES: ReadonlyMap<string, string> = new Map()
/** The statuses that claim data is arriving: the only ones a stopped stream takes back. */
const SAYS_CONNECTED: ReadonlySet<string> = new Set(['connected', 'streaming'])

/** The parts as the rows read them: one whose data stopped is `not_connected` (§6). */
function withStopped(parts: readonly BenchPart[], stale: ReadonlySet<string>): BenchPart[] {
  return parts.map((part) => {
    const { status } = part.view
    if (!stale.has(part.partId) || !SAYS_CONNECTED.has(status.kind)) return part
    return { ...part, view: { ...part.view, status: { ...status, kind: 'not_connected' } } }
  })
}

function belongsTo(item: BenchItem, part: BenchPart): boolean {
  if (part.itemId === item.id) return true
  if (item.kind === 'part') return part.partId === item.id
  if (item.kind !== 'robot' || part.view.root_id !== item.id) return false
  return item.part_ids === undefined || item.part_ids.includes(part.partId)
}

function viewStatus(view: PartView): PartStatus {
  const { kind, at } = view.status
  if (kind !== 'last_seen') return { kind }
  return at === null ? { kind: 'not_connected' } : { kind: 'last_seen', at }
}

function partRow(part: BenchPart, now: number): PickerPartRow {
  const status = viewStatus(part.view)
  return {
    partId: part.partId,
    name: part.view.name,
    status,
    word: statusLabel(status, now),
    // Every part kind has its window since P5: no part row carries a "later update" line.
    note: null
  }
}

function itemName(
  item: BenchItem,
  own: readonly BenchPart[],
  sessions: readonly BenchSession[]
): string | null {
  if (item.kind === 'scene') return BENCH_COPY.window.titles.scene
  if (item.kind === 'session') {
    const session = sessions.find((s) => s.id === item.id)
    return session ? (session.subject?.name ?? session.label) : null
  }
  const first = own[0]?.view
  if (!first) return null
  return item.kind === 'robot' ? (first.robot_name ?? first.name) : first.name
}

/**
 * A row that reaches no part. A scene, or a session still in the list (a raw device, a simulator
 * scene SOL started), reads its name with no word; only what the person can no longer see reads
 * `No longer available` (live-bench.md §4), as the board model counts it missing.
 */
function bareRow(item: BenchItem, name: string | null): PickerItemRow {
  const bare = { item, status: null, note: null, partIds: [], parts: [] }
  const gone = BENCH_COPY.picker.gone
  const known = item.kind === 'scene' || (item.kind === 'session' && name !== null)
  if (known) return { ...bare, name: name ?? '', word: null }
  return name === null ? { ...bare, name: gone, word: null } : { ...bare, name, word: gone }
}

/** A `cad` row: the CAD node's name with no ring and no word; it can be taken off. */
function cadRow(item: BenchItem, cadNames: ReadonlyMap<string, string>): PickerItemRow {
  const name = cadItemName(item, cadNames)
  return { item, name, status: null, word: null, note: null, partIds: [], parts: [] }
}

/** A part as `Not connected`: whatever its view says, this row's connection is not live. */
const asNotConnected = (part: BenchPart): BenchPart => ({
  ...part,
  view: { ...part.view, status: { ...part.view.status, kind: 'not_connected' } }
})

/**
 * A `session` item whose own session has no open connection (ended over REST or from anywhere,
 * or listed active with its link down) reads its parts `Not connected` (P9 item 11): their part
 * views may say connected through another session (a replay of the same parts), never this one.
 */
function ownConnectionEnded(item: BenchItem, sessions: readonly BenchSession[]): boolean {
  if (item.kind !== 'session') return false
  return !sessions.some((session) => session.id === item.id && connectionOpen(session))
}

function pickerRow(
  item: BenchItem,
  reached: readonly BenchPart[],
  sessions: readonly BenchSession[],
  now: number
): PickerItemRow {
  const ended = ownConnectionEnded(item, sessions)
  const parts = ended
    ? reached.map((part) => (belongsTo(item, part) ? asNotConnected(part) : part))
    : reached
  const own = parts.filter((part) => belongsTo(item, part))
  const name = itemName(item, own, sessions)
  if (item.kind === 'scene' || own.length === 0) return bareRow(item, name)
  const rows = inPartOrder(
    own.map((part) => partRow(part, now)),
    (row) => row.name,
    (row) => row.partId
  )
  const { status, connected, total } = itemStatus(item, parts)
  const mixed = new Set(own.map((part) => part.view.status.kind)).size > 1
  const several = rows.length > 1
  return {
    item,
    name: name ?? rows[0].name,
    status,
    word: mixed ? BENCH_COPY.picker.mixed(connected, total) : statusLabel(status, now),
    note: several ? null : rows[0].note,
    partIds: own.map((part) => part.partId),
    parts: several ? rows : []
  }
}

/**
 * A robot "Show on Live Bench" put there that no session with an open connection carries: it was
 * kept as Not connected (live-bench.md §4, §7). A row whose robot a session carries has no button.
 */
function withConnect(
  row: PickerItemRow,
  sessions: readonly BenchSession[],
  views: readonly PartView[]
): PickerItemRow {
  const { item, partIds } = row
  if (item.kind !== 'robot' || item.via !== 'show' || partIds.length === 0) return row
  const own = new Set(partIds)
  const carried = sessions.some(
    (session) => connectionOpen(session) && sessionCarries(session, views).some((id) => own.has(id))
  )
  return carried ? row : { ...row, connectable: true }
}

function ConnectButton({
  row,
  on
}: {
  row: PickerItemRow
  on: RowActions
}): React.JSX.Element | null {
  const { connect } = on
  if (connect === undefined || row.connectable !== true) return null
  return (
    <Button
      size="sm"
      kind="soft"
      aria-label={`${TWIN_COPY.connect} ${row.name}`}
      onClick={() => connect(row.item)}
    >
      {TWIN_COPY.connect}
    </Button>
  )
}

function findingIdsOf(partIds: readonly string[], on: RowActions): string[] {
  const ids = partIds.flatMap((id) => (on.findingsByPart.get(id) ?? []).map((f) => f.id))
  return [...new Set(ids)]
}

function Ring({ status }: { status: PartStatus | null }): React.JSX.Element | null {
  if (status === null) return null
  return <span className="bench-picker__ring" data-status={status.kind} aria-hidden="true" />
}

function RowName({
  id,
  name,
  partIds,
  toTwin = false,
  onChoose
}: {
  id: string
  name: string
  partIds: string[]
  /** A `cad` row: choosing it (no part ids) lands on the Digital twin window. */
  toTwin?: boolean
  onChoose: (partIds: string[]) => void
}): React.JSX.Element {
  if (partIds.length === 0 && !toTwin) {
    return (
      <span id={id} className="bench-picker__name">
        {name}
      </span>
    )
  }
  return (
    <button id={id} type="button" className="bench-picker__name" onClick={() => onChoose(partIds)}>
      {name}
    </button>
  )
}

function RowWord({
  word,
  expanded,
  onToggle
}: {
  word: string | null
  /** Set on a row that opens to its parts. */
  expanded?: boolean
  onToggle: () => void
}): React.JSX.Element | null {
  if (word === null) return null
  if (expanded === undefined) return <span className="bench-picker__word">{word}</span>
  return (
    <button
      type="button"
      className="bench-picker__word"
      aria-expanded={expanded}
      onClick={onToggle}
    >
      {word}
    </button>
  )
}

function TakeOff({ nameId, onClick }: { nameId: string; onClick: () => void }): React.JSX.Element {
  return (
    <button type="button" className="bench-picker__off" aria-describedby={nameId} onClick={onClick}>
      {BENCH_COPY.picker.takeOff}
    </button>
  )
}

function PartRow({ row, on }: { row: PickerPartRow; on: RowActions }): React.JSX.Element {
  const nameId = useId()
  return (
    <li className="bench-picker__row">
      <div className="bench-picker__line">
        <Ring status={row.status} />
        <RowName id={nameId} name={row.name} partIds={[row.partId]} onChoose={on.choose} />
        <RowWord word={row.word} onToggle={() => undefined} />
        <FindingTagStrip findingIds={findingIdsOf([row.partId], on)} onJump={on.jump} />
        <TakeOff nameId={nameId} onClick={() => on.takeOffPart(row.partId)} />
      </div>
      {row.note && <p className="bench-picker__note">{row.note}</p>}
    </li>
  )
}

function ItemRow({ row, on }: { row: PickerItemRow; on: RowActions }): React.JSX.Element {
  const nameId = useId()
  const [expanded, setExpanded] = useState(false)
  const opens = row.parts.length > 0
  return (
    <li className="bench-picker__row">
      <div className="bench-picker__line">
        <Ring status={row.status} />
        <RowName
          id={nameId}
          name={row.name}
          partIds={row.partIds}
          toTwin={row.item.kind === 'cad'}
          onChoose={on.choose}
        />
        <RowWord
          word={row.word}
          expanded={opens ? expanded : undefined}
          onToggle={() => setExpanded((was) => !was)}
        />
        <FindingTagStrip findingIds={findingIdsOf(row.partIds, on)} onJump={on.jump} />
        <ConnectButton row={row} on={on} />
        <TakeOff nameId={nameId} onClick={() => on.takeOff(row.item)} />
      </div>
      {row.note && <p className="bench-picker__note">{row.note}</p>}
      {opens && expanded && (
        <ul className="bench-picker__parts">
          {row.parts.map((part) => (
            <PartRow key={part.partId} row={part} on={on} />
          ))}
        </ul>
      )}
    </li>
  )
}

/** Arrow keys move between the list's controls, wrapping at either end. */
function movePickerFocus(panel: HTMLElement, key: string): boolean {
  if (key !== 'ArrowDown' && key !== 'ArrowUp') return false
  const buttons = [...panel.querySelectorAll<HTMLElement>('button')]
  if (buttons.length === 0) return true
  const step = key === 'ArrowDown' ? 1 : -1
  const at = buttons.indexOf(document.activeElement as HTMLElement)
  const from = at < 0 ? (step > 0 ? -1 : 0) : at
  buttons[(from + step + buttons.length) % buttons.length].focus()
  return true
}

function usePickerActions(props: BenchPickerProps, popover: HeaderPopover): RowActions {
  const { findingsByPart, onChoose, onTakeOff, onTakeOffPart, onJump, onConnect } = props
  const { close } = popover
  return {
    findingsByPart,
    connect: onConnect,
    choose: (partIds) => {
      close(false)
      onChoose(partIds)
    },
    takeOff: onTakeOff,
    takeOffPart: onTakeOffPart,
    jump: (findingId) => {
      close(false)
      onJump?.(findingId)
    }
  }
}

export function BenchPicker(props: BenchPickerProps): React.JSX.Element {
  const { items, views, sessions = [], now } = props
  const parts = withStopped(props.parts, props.stalePartIds ?? NO_STALE)
  const popover = useHeaderPopover()
  const labelId = useId()
  const on = usePickerActions(props, popover)
  const { open, panel, trigger, toggle } = popover
  useEffect(() => {
    if (open) panel.current?.querySelector<HTMLElement>('button')?.focus()
  }, [open, panel])
  // The rows' `Last seen` words read a clock moved once a second, not the time of each render.
  const clock = useWindowClock()
  const at = now ?? clock
  const cadNames = props.cadNames ?? NO_CAD_NAMES
  const rows = items.map((item) =>
    item.kind === 'cad'
      ? cadRow(item, cadNames)
      : withConnect(pickerRow(item, parts, sessions, at), sessions, views)
  )
  const onKeyDown = (event: React.KeyboardEvent<HTMLDivElement>): void => {
    if (movePickerFocus(event.currentTarget, event.key)) event.preventDefault()
  }
  return (
    <div className="bench-picker">
      <button
        ref={trigger}
        type="button"
        className="bench-picker__trigger"
        aria-expanded={open}
        aria-haspopup="dialog"
        onClick={toggle}
      >
        <span id={labelId} className="bench-picker__label">
          {benchLabel({ items: [...items] }, views, sessions, cadNames) || BENCH_COPY.picker.gone}
        </span>
        <Icons.chevronDown size={12} />
      </button>
      {open && (
        <div
          ref={panel}
          className="bench-picker__list"
          role="dialog"
          aria-labelledby={labelId}
          onKeyDown={onKeyDown}
        >
          <ul className="bench-picker__rows">
            {rows.map((row) => (
              <ItemRow key={row.item.id} row={row} on={on} />
            ))}
          </ul>
        </div>
      )}
    </div>
  )
}
