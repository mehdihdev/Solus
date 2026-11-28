/**
 * The add menu (live-bench.md §7): a popover under `+ Add`, over a scrim on the grid. Its rows
 * come from `buildAddMenu` over the screen's one part-views read; it starts nothing itself
 * (`onAdd`, `onOpenRun` and `onOnboard` belong to the screen). Escape and an outside click close
 * it and give the focus back to the opener. Every name is React text.
 */
import { useEffect, useId, useLayoutEffect, useMemo, useRef, useState } from 'react'
import { Button } from '../../../components/ui/Button'
import { useWorkspaceStore } from '../../../store/workspaceStore'
import { requestSimulationNode } from '../../graph/simulationAnchor'
import { BENCH_COPY } from '../benchCopy.constants'
import type { BenchItem, PartView } from '../benchScreen.types'
import type { BenchItemInput } from '../layout/benchLayoutStore'
import type { RunSummary } from '../runs/runsApi'
import {
  buildAddMenu,
  type AddMenuCadRow,
  type AddMenuFileRow,
  type AddMenuGroup,
  type AddMenuHardwareRow,
  type AddMenuInput,
  type AddMenuModel,
  type AddMenuPartRow,
  type AddMenuRow,
  type AddMenuSimRow
} from './benchAddMenuModel'
import type { CameraPresence } from './useBenchAddSources'
import { useCadMenuRows } from './useCadMenuRows'
import './benchAddMenu.css'

/** The copy's middle dot, before a row's status words. */
const SEP = ' · '

export interface BenchAddMenuProps {
  views: readonly PartView[]
  items: readonly BenchItem[]
  runs: readonly RunSummary[]
  /** The runs read failed: the Recordings group says so. */
  runsFailed?: boolean
  /** This computer's cameras (presence never sees a camera): a camera part's row reads them, and
   *  the count of cameras not tied to a part you can see (P5C) comes from the answer. A boolean
   *  is P5's video-input check. */
  cameraHere?: boolean | CameraPresence
  /** The part views were read and the newest read did not fail (the untied cameras line waits
   *  for it). Absent: false. */
  viewsRead?: boolean
  now?: number
  /** What opened the menu; the focus goes back to it on close. Else the element focused at open. */
  openerRef?: React.RefObject<HTMLElement | null>
  onAdd: (item: BenchItemInput) => void
  onOpenRun: (run: RunSummary) => void
  /** The file row's `[Open]` (P6): the screen opens its file picker; the menu then closes. */
  onOpenFile?: () => void
  /** The Simulation row's `[Open]` (P9): the shell goes to the Workspace. The menu has already asked
   *  for the Simulation node (`requestSimulationNode`) and closes after. */
  onOpenSimulation?: () => void
  onOnboard: () => void
  onClose: () => void
}

interface RowHandlers {
  onAdd: (item: BenchItemInput) => void
  onOpenRun: (run: RunSummary) => void
  onOpenFile: () => void
  onOpenSim: () => void
}

function RowAction({
  onBench,
  add,
  describedBy,
  onAdd
}: {
  onBench: boolean
  add: BenchItemInput | null
  describedBy?: string
  onAdd: (item: BenchItemInput) => void
}): React.JSX.Element | null {
  if (onBench) return <span className="bench-add-menu__on">{BENCH_COPY.menu.onBench}</span>
  if (add === null) return null
  return (
    <Button kind="soft" size="sm" aria-describedby={describedBy} onClick={() => onAdd(add)}>
      {BENCH_COPY.menu.addButton}
    </Button>
  )
}

function PartLine({
  row,
  onAdd
}: {
  row: AddMenuPartRow
  onAdd: (item: BenchItemInput) => void
}): React.JSX.Element {
  const nameId = useId()
  return (
    <div className="bench-add-menu__line" data-connected={row.connected}>
      <span className="bench-add-menu__dot" aria-hidden="true" />
      <span className="bench-add-menu__label">
        <span id={nameId} className="bench-add-menu__name">
          {row.name}
        </span>
        {row.model && <span className="bench-add-menu__model">{row.model}</span>}
        <span className="bench-add-menu__status">{`${SEP}${row.status}`}</span>
      </span>
      <RowAction onBench={row.onBench} add={row.add} describedBy={nameId} onAdd={onAdd} />
    </div>
  )
}

function HardwareRow({
  row,
  onAdd
}: {
  row: AddMenuHardwareRow
  onAdd: (item: BenchItemInput) => void
}): React.JSX.Element {
  const [expanded, setExpanded] = useState(false)
  const parts = useRef<HTMLUListElement>(null)
  useEffect(() => {
    if (expanded) parts.current?.querySelector<HTMLElement>('li')?.focus()
  }, [expanded])
  return (
    <li className="bench-add-menu__row">
      <PartLine row={row} onAdd={onAdd} />
      {row.partsLine !== null && (
        <button
          type="button"
          className="bench-add-menu__sub"
          aria-expanded={expanded}
          onClick={() => setExpanded((was) => !was)}
        >
          {expanded ? BENCH_COPY.menu.hideParts : row.partsLine}
        </button>
      )}
      {expanded && (
        <ul ref={parts} className="bench-add-menu__parts">
          {row.parts.map((part) => (
            <li key={part.key} className="bench-add-menu__row" tabIndex={-1}>
              <PartLine row={part} onAdd={onAdd} />
            </li>
          ))}
        </ul>
      )}
    </li>
  )
}

function TitledRow({
  title,
  sub,
  action
}: {
  title: string
  sub?: string
  action?: React.ReactNode
}): React.JSX.Element {
  return (
    <li className="bench-add-menu__row">
      <div className="bench-add-menu__line">
        <span className="bench-add-menu__label">
          <span className="bench-add-menu__name">{title}</span>
          {sub && <span className="bench-add-menu__note">{sub}</span>}
        </span>
        {action}
      </div>
    </li>
  )
}

function RunOpen({
  run,
  onOpenRun
}: {
  run: RunSummary
  onOpenRun: (run: RunSummary) => void
}): React.JSX.Element {
  return (
    <Button kind="soft" size="sm" onClick={() => onOpenRun(run)}>
      {BENCH_COPY.menu.open}
    </Button>
  )
}

/** A CAD node (P8): `<name> · assembly` (or `part`) and `Add`, or `On the bench`. */
function CadRow({
  row,
  onAdd
}: {
  row: AddMenuCadRow
  onAdd: (item: BenchItemInput) => void
}): React.JSX.Element {
  const nameId = useId()
  return (
    <li className="bench-add-menu__row">
      <div className="bench-add-menu__line">
        <span className="bench-add-menu__label">
          <span id={nameId} className="bench-add-menu__name">
            {row.title}
          </span>
          <span className="bench-add-menu__status">{`${SEP}${row.sub}`}</span>
        </span>
        <RowAction onBench={row.onBench} add={row.add} describedBy={nameId} onAdd={onAdd} />
      </div>
    </li>
  )
}

/** An action row's `[Open]` (the file row's, the Simulation row's): named with its row, so it is
 *  never taken for a past session's Open or for another action row's. */
function ActionOpen({
  row,
  onOpen
}: {
  row: AddMenuFileRow | AddMenuSimRow
  onOpen: () => void
}): React.JSX.Element {
  return (
    <Button kind="soft" size="sm" aria-label={`${row.open} ${row.title}`} onClick={onOpen}>
      {row.open}
    </Button>
  )
}

function MenuRow({ row, on }: { row: AddMenuRow; on: RowHandlers }): React.JSX.Element {
  if (row.type === 'hardware') return <HardwareRow row={row} onAdd={on.onAdd} />
  if (row.type === 'cad') return <CadRow row={row} onAdd={on.onAdd} />
  if (row.type === 'file' || row.type === 'sim') {
    const open = (
      <ActionOpen row={row} onOpen={row.type === 'file' ? on.onOpenFile : on.onOpenSim} />
    )
    return <TitledRow title={row.title} sub={row.sub} action={open} />
  }
  return <TitledRow title={row.label} action={<RunOpen run={row.run} onOpenRun={on.onOpenRun} />} />
}

function MenuGroup({
  group,
  on,
  runsFailed
}: {
  group: AddMenuGroup
  on: RowHandlers
  runsFailed: boolean
}): React.JSX.Element {
  const headingId = useId()
  return (
    <section className="bench-add-menu__group" aria-labelledby={headingId}>
      <h3 id={headingId} className="bench-add-menu__heading">
        {group.title}
      </h3>
      {group.key === 'recordings' && runsFailed && (
        <p className="bench-add-menu__failed">{BENCH_COPY.sessions.loadFailed}</p>
      )}
      <ul className="bench-add-menu__rows">
        {group.rows.map((row) => (
          <MenuRow key={row.key} row={row} on={on} />
        ))}
      </ul>
    </section>
  )
}

/** The foot: the cameras not tied to a part you can see (P5C; words only, no camera named), then
 *  `Onboard new hardware`. */
function MenuFoot(props: { menu: AddMenuModel; onOnboard: () => void }): React.JSX.Element {
  const { menu, onOnboard } = props
  return (
    <>
      {menu.untied !== null && <p className="bench-add-menu__note">{menu.untied}</p>}
      <button type="button" className="bench-add-menu__onboard" onClick={onOnboard}>
        {menu.onboard}
      </button>
    </>
  )
}

/** Escape and a press outside the panel (the scrim included) close; the opener gets the focus. */
function useDismiss(
  panel: React.RefObject<HTMLElement | null>,
  openerRef: React.RefObject<HTMLElement | null> | undefined,
  onClose: () => void
): () => void {
  const [opener] = useState(() => document.activeElement)
  const close = useRef(onClose)
  useLayoutEffect(() => {
    close.current = (): void => {
      const target = openerRef?.current ?? opener
      if (target instanceof HTMLElement) target.focus()
      onClose()
    }
  })
  useEffect(() => {
    const onDown = (event: MouseEvent): void => {
      const target = event.target as Node | null
      if (target === null || panel.current?.contains(target)) return
      if (openerRef?.current?.contains(target)) return
      close.current()
    }
    // A key pressed inside the panel stops at its own handler; this catches Escape once the
    // focus has left the panel (an Add swaps its button out, a click on plain text).
    const onKey = (event: KeyboardEvent): void => {
      if (event.key === 'Escape') close.current()
    }
    document.addEventListener('mousedown', onDown)
    document.addEventListener('keydown', onKey)
    return () => {
      document.removeEventListener('mousedown', onDown)
      document.removeEventListener('keydown', onKey)
    }
  }, [panel, openerRef])
  return () => close.current()
}

/** The menu's rows: the input given and the CAD rows read for the menu's words. */
function useBamModel(given: Omit<AddMenuInput, 'cadNodes'>): AddMenuModel {
  const { views, items, runs, now, query = '', cameraHere, viewsRead } = given
  const projectId = useWorkspaceStore((state) => state.project?.id ?? null)
  const cadNodes = useCadMenuRows(projectId, query)
  return useMemo(
    () => buildAddMenu({ views, items, runs, now, query, cameraHere, cadNodes, viewsRead }),
    [views, items, runs, now, query, cameraHere, cadNodes, viewsRead]
  )
}

export function BenchAddMenu({
  views,
  items,
  runs,
  runsFailed = false,
  cameraHere = false,
  viewsRead = false,
  now,
  openerRef,
  onAdd,
  onOpenRun,
  onOpenFile,
  onOpenSimulation,
  onOnboard,
  onClose
}: BenchAddMenuProps): React.JSX.Element {
  const [query, setQuery] = useState('')
  const [openedAt] = useState(() => now ?? Date.now())
  const given = { views, items, runs, now: now ?? openedAt, query, cameraHere, viewsRead }
  const menu = useBamModel(given)
  const panel = useRef<HTMLDivElement>(null)
  const search = useRef<HTMLInputElement>(null)
  const titleId = useId()
  const close = useDismiss(panel, openerRef, onClose)
  useEffect(() => {
    search.current?.focus()
  }, [])
  const onKeyDown = (event: React.KeyboardEvent): void => {
    if (event.key !== 'Escape') return
    event.stopPropagation()
    close()
  }
  const openFile = (): void => {
    onOpenFile?.()
    close()
  }
  const openSimulation = (): void => {
    // Asked first: the next Workspace mount selects the node once.
    requestSimulationNode()
    onOpenSimulation?.()
    close()
  }
  const on: RowHandlers = { onAdd, onOpenRun, onOpenFile: openFile, onOpenSim: openSimulation }
  return (
    <>
      <div className="bench-add-menu__scrim" aria-hidden="true" />
      <div
        ref={panel}
        className="bench-add-menu"
        role="dialog"
        aria-labelledby={titleId}
        onKeyDown={onKeyDown}
      >
        <h2 id={titleId} className="bench-add-menu__title">
          {BENCH_COPY.menu.title}
        </h2>
        <input
          ref={search}
          type="search"
          className="bench-add-menu__search"
          aria-label={BENCH_COPY.menu.search}
          placeholder={BENCH_COPY.menu.search}
          value={query}
          onChange={(event) => setQuery(event.target.value)}
        />
        <div className="bench-add-menu__body">
          {menu.groups.map((group) => (
            <MenuGroup key={group.key} group={group} on={on} runsFailed={runsFailed} />
          ))}
          <MenuFoot menu={menu} onOnboard={onOnboard} />
        </div>
      </div>
    </>
  )
}
