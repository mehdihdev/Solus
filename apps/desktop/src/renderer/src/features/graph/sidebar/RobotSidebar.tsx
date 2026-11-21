// The side panel for a Physical Robot (SOLUSDEV-326 P4, Design B1; docs/wireflows/workspace.md):
// the head (name, Rename, the Robot and status chips, its facts), then only the sections there
// is something true to say in: Parts, Config, Calibration, Live Bench, In this workspace,
// Pending suggestions, and the two-step delete last. Propose, never assert: counts and status
// come from the snapshot and the shell's device rows, everything else from a read that renders
// nothing when it failed. A legacy `robot_category` row (retired by migration a32600000001)
// still lists what it contains.
import { useMemo, useState, type ReactNode } from 'react'
import { Button } from '../../../components/ui/Button'
import {
  acceptHardwareSuggestion,
  rejectHardwareSuggestion,
  setInGraph,
  type DetectedDeviceOut,
  type HardwareSuggestion
} from '../../../lib/api/hardware'
import type { Entity, Relation } from '../../../lib/api/resources'
import type { SolMode } from '../../../store/settingsStore'
import { useDeviceStore } from '../../hardware/deviceStore'
import { robotRows, type PartRow } from '../../hardware/partsModel'
import { statusLabel, type PartStatus } from '../../hardware/partStatus'
import '../../hardware/partsList.css'
import { pageAnchors } from '../../sol/pageAnchors'
import { openSidebar } from '../../sol/sidebar/sidebarActions'
import { SOL_SEND_MODE } from '../../sol/solWindowStore'
import { useSolChat } from '../../sol/useSolChat'
import { HardwareConfigPanel } from '../hardware/HardwareConfigPanel'
import { hardwareErrorText } from '../hardware/hardwareErrorText'
import { editableRobot, type RobotSession, type RobotView } from '../robots/robotSession'
import { RobotRenameEditor } from './RobotRenameEditor'
import { TwoStepDelete } from './TwoStepDelete'
import { childrenOf, useRobotReads, type RobotReads } from './useRobotSidebar'

export interface RobotSidebarProps {
  entity: Entity
  session: RobotSession
  state: RobotView
  online: boolean
  mode: SolMode
  entities: readonly Entity[]
  relations: readonly Relation[]
  onChanged: (removedId?: string) => void
  onReveal: (entityId: string) => void
  /** Absent where there is no Live Bench to go to: the section is not drawn. */
  onShowOnBench?: (robot: Entity) => void
}

const CATEGORY = {
  Guide: 'Parts assigned to this category appear inside.',
  Expert: 'Assigned parts inside.'
} as const
const NO_DEVICES: readonly DetectedDeviceOut[] = []
const plural = (count: number, noun: string): string => `${count} ${noun}${count === 1 ? '' : 's'}`

/** The one connection word the status chip does not say: a local connection that failed. */
function failedConnection(entity: Entity): string | null {
  const connection = entity.properties?.connection
  if (typeof connection !== 'object' || connection === null) return null
  const value = connection as Record<string, unknown>
  if (value.managed_by !== 'local_runtime' || value.status !== 'failed') return null
  return typeof value.error === 'string'
    ? `Connection failed. ${value.error}`
    : 'Connection failed. Retry from the saved hardware.'
}

/** The robot's status and its parts' rows, read the way the Hardware page reads them, from the
 *  shell's one copy of the device rows (another project's rows say nothing here). */
function useRobotRows({ entity, session, entities, relations }: RobotSidebarProps): {
  rows: PartRow[]
  status: PartStatus
} {
  const mine = useDeviceStore((state) => state.projectId === session.projectId)
  const devices = useDeviceStore((state) => state.devices)
  const left = useDeviceStore((state) => state.left)
  return useMemo(
    () =>
      robotRows(
        entity,
        childrenOf(entity.id, entities, relations),
        entities.filter((candidate) => candidate.type === 'machine'),
        mine ? devices : NO_DEVICES,
        mine ? left : NO_DEVICES
      ),
    [entity, entities, relations, mine, devices, left]
  )
}

function Section({
  label,
  count,
  children
}: {
  label: string
  count?: number
  children: ReactNode
}): React.JSX.Element {
  return (
    <section className="robot-sec" aria-label={label}>
      <h3>
        {label}
        {count !== undefined && <span> · {count}</span>}
      </h3>
      {children}
    </section>
  )
}

function Rename({
  entity,
  session,
  state
}: Pick<RobotSidebarProps, 'entity' | 'session' | 'state'>): React.JSX.Element {
  const [editing, setEditing] = useState(false)
  if (editing)
    return (
      <RobotRenameEditor
        entity={entity}
        session={session}
        state={state}
        onClose={() => setEditing(false)}
      />
    )
  return (
    <Button kind="bare" size="sm" disabled={state.busy !== null} onClick={() => setEditing(true)}>
      Rename
    </Button>
  )
}

function Head({
  props,
  canEdit,
  status,
  parts,
  reads
}: {
  props: RobotSidebarProps
  canEdit: boolean
  status: PartStatus
  parts: number
  reads: RobotReads | null
}): React.JSX.Element {
  const { entity } = props
  const failed = failedConnection(entity)
  const brains = reads?.brains ? ` · ${plural(reads.brains, 'brain')}` : ''
  return (
    <header className="robot-panel-head">
      <h2>{entity.name}</h2>
      {canEdit && <Rename entity={entity} session={props.session} state={props.state} />}
      <div className="robot-chips">
        <span className="robot-chip">Robot</span>
        <span className="robot-chip" data-status={status.kind}>
          {statusLabel(status)}
        </span>
      </div>
      <span className="robot-facts">
        robot · {plural(parts, 'part')}
        {brains}
      </span>
      {reads?.identityNote && <p>{reads.identityNote}</p>}
      {failed && <p role="alert">{failed}</p>}
    </header>
  )
}

function Parts({ rows }: { rows: readonly PartRow[] }): React.JSX.Element {
  return (
    <Section label="Parts" count={rows.length}>
      <ul>
        {rows.map((row) => (
          <li key={row.id} className="robot-row">
            <span aria-hidden="true" className={`hw-dot hw-dot-${row.status.kind}`} />
            <b>{row.name}</b>
            <span>
              {[row.what, statusLabel(row.status).toLowerCase()].filter(Boolean).join(' · ')}
            </span>
          </li>
        ))}
      </ul>
    </Section>
  )
}

function Config({
  projectId,
  robotId,
  version,
  mode
}: {
  projectId: string
  robotId: string
  version: number
  mode: SolMode
}): React.JSX.Element {
  const [open, setOpen] = useState(false)
  return (
    <Section label="Config">
      <div className="robot-row">
        <span className="robot-ref">.solus / environment / hardware · version {version}</span>
        <Button kind="ghost" size="sm" onClick={() => setOpen(!open)}>
          {open ? 'Close' : 'Open'}
        </Button>
      </div>
      {mode === 'Guide' && <p>Identity, bus map, channels, limits. Each value says who set it.</p>}
      {open && <HardwareConfigPanel projectId={projectId} entityId={robotId} online />}
    </Section>
  )
}

/** Provenance names a role, never a person. */
const SET_BY: Record<string, string> = {
  user: 'set by hand',
  sol: 'set by SOL',
  repo: 'from the repo',
  library: 'from the library',
  detected: 'detected'
}

/** Its own component so only it subscribes to the chat. The robot rides as a mention, never as
 *  its name in the text: a name can come from an ingested file (prompt injection). The
 *  `hardware` surface confirms every change. */
function Recalibrate({ projectId, robotId }: { projectId: string; robotId: string }): ReactNode {
  const chat = useSolChat(projectId, 'hardware')
  const ask = (): void => {
    const anchors = pageAnchors([])
    void chat.send('Recalibrate this robot.', SOL_SEND_MODE, [robotId], false, undefined, anchors)
    openSidebar('workspace', 'button')
  }
  return (
    <Button kind="ghost" size="sm" onClick={ask}>
      Recalibrate
    </Button>
  )
}

function Calibration({
  projectId,
  robotId,
  by
}: {
  projectId: string
  robotId: string
  by: readonly string[]
}): React.JSX.Element {
  const who = by.map((role) => SET_BY[role] ?? role).join(', ')
  return (
    <Section label="Calibration">
      <div className="robot-row">
        <span aria-hidden="true" className="hw-dot hw-dot-connected" />
        <span>{who ? `Saved · ${who}` : 'Saved'}</span>
        <Recalibrate projectId={projectId} robotId={robotId} />
      </div>
    </Section>
  )
}

/** Only for a robot that records who onboarded it: the server refuses everyone for the rest, and
 *  tells anyone but that person so in its own words. Never an optimistic hide. */
function InWorkspace({
  projectId,
  robotId,
  onRemoved
}: {
  projectId: string
  robotId: string
  onRemoved: (removedId: string) => void
}): React.JSX.Element {
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const remove = async (): Promise<void> => {
    setBusy(true)
    setError(null)
    try {
      await setInGraph(projectId, robotId, false)
      onRemoved(robotId)
    } catch (failure) {
      setError(hardwareErrorText(failure))
      setBusy(false)
    }
  }
  return (
    <Section label="In this workspace">
      <p>Removing it from the graph keeps it in your hardware connections.</p>
      <div>
        <Button kind="bare" size="sm" disabled={busy} onClick={() => void remove()}>
          Remove from graph
        </Button>
      </div>
      {error && <p role="alert">{error}</p>}
    </Section>
  )
}

function Suggestions({
  suggestions,
  projectId,
  onChanged
}: {
  suggestions: readonly HardwareSuggestion[]
  projectId: string
  onChanged: () => void
}): React.JSX.Element {
  const [busy, setBusy] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)
  const decide = async (suggestion: HardwareSuggestion, accept: boolean): Promise<void> => {
    setBusy(suggestion.id)
    setError(null)
    try {
      if (accept) await acceptHardwareSuggestion(projectId, suggestion.id)
      else await rejectHardwareSuggestion(projectId, suggestion.id)
      onChanged()
    } catch (failure) {
      setError(hardwareErrorText(failure))
    } finally {
      setBusy(null)
    }
  }
  return (
    <Section label="Pending suggestions">
      <ul>
        {suggestions.map((suggestion) => (
          <li key={suggestion.id} aria-label={suggestion.subject_ref}>
            <span>{suggestion.subject_ref}</span>
            <code className="node-sidebar-mono">{suggestion.tier}</code>
            {suggestion.reason && <p>{suggestion.reason}</p>}
            <div className="node-sidebar-actions">
              <Button
                kind="primary"
                size="sm"
                disabled={busy !== null}
                onClick={() => void decide(suggestion, true)}
              >
                Accept
              </Button>
              <Button
                size="sm"
                disabled={busy !== null}
                onClick={() => void decide(suggestion, false)}
              >
                Reject
              </Button>
            </div>
          </li>
        ))}
      </ul>
      {error && <p role="alert">{error}</p>}
    </Section>
  )
}

/** The sections a read fills; nothing while the reads are unknown or failed. */
function ReadSections({
  props,
  reads
}: {
  props: RobotSidebarProps
  reads: RobotReads | null
}): ReactNode {
  const { entity, session, mode } = props
  const projectId = session.projectId
  return (
    <>
      {reads?.config && (
        <Config
          projectId={projectId}
          robotId={entity.id}
          version={reads.config.version}
          mode={mode}
        />
      )}
      {reads?.calibration && (
        <Calibration projectId={projectId} robotId={entity.id} by={reads.calibration} />
      )}
    </>
  )
}

function Delete({ entity, session, state }: RobotSidebarProps): React.JSX.Element {
  const [armed, setArmed] = useState(false)
  const error = state.error?.key === entity.id ? state.error.message : null
  return (
    <div className="robot-sec">
      <TwoStepDelete
        label="Delete robot"
        detail={`Delete ${entity.name}? Its parts and other links are retained.`}
        armed={armed}
        busy={state.busy !== null}
        error={armed ? error : null}
        onArm={() => setArmed(true)}
        onDisarm={() => setArmed(false)}
        onConfirm={() => session.remove(entity)}
      />
    </div>
  )
}

function RobotRail(props: RobotSidebarProps): React.JSX.Element {
  const { entity, session, online, entities, onChanged, onShowOnBench } = props
  const projectId = session.projectId
  const reads = useRobotReads(projectId, entity, online, entities)
  const { rows, status } = useRobotRows(props)
  const canEdit = online && editableRobot(entity, projectId)
  const removable = online && typeof entity.properties?.onboarded_by === 'string'
  return (
    <div className="robot-panel">
      <Head props={props} canEdit={canEdit} status={status} parts={rows.length} reads={reads} />
      {rows.length > 0 && <Parts rows={rows} />}
      <ReadSections props={props} reads={reads} />
      {onShowOnBench && (
        <Section label="Live Bench">
          <div>
            <Button kind="soft" size="sm" onClick={() => onShowOnBench(entity)}>
              Show on Live Bench
            </Button>
          </div>
        </Section>
      )}
      {removable && <InWorkspace projectId={projectId} robotId={entity.id} onRemoved={onChanged} />}
      {reads && reads.suggestions.length > 0 && (
        <Suggestions suggestions={reads.suggestions} projectId={projectId} onChanged={onChanged} />
      )}
      {canEdit && <Delete {...props} />}
    </div>
  )
}

export function RobotSidebar(props: RobotSidebarProps): ReactNode {
  const { entity, mode, entities, relations, onReveal } = props
  // Only a legacy `robot_category` row takes the branch below; nothing writes one any more.
  if (entity.type !== 'robot_category') return <RobotRail {...props} />
  return (
    <>
      <h2>{entity.name}</h2>
      <p>{CATEGORY[mode]}</p>
      <ul>
        {childrenOf(entity.id, entities, relations).map((part) => (
          <li key={part.id} aria-label={part.name}>
            <button
              type="button"
              className="node-sidebar-link"
              aria-label={`Reveal ${part.name}`}
              onClick={() => onReveal(part.id)}
            >
              {part.name}
            </button>
          </li>
        ))}
      </ul>
    </>
  )
}
