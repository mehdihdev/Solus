// The Workspace side panel of a CAD node (SOLUSDEV-330 P8-19, spec 1.17; docs/wireflows/
// workspace.md "CAD node panel"): the head (name, and `<n> bodies · <m> joints` from one twin read
// of the node as a `cad` root, zero connector calls), Inside (its `part_of` children from the
// neighbourhood the connections already draw, no second read), Live Bench (only where the bench
// can be opened), then the connections. A section with no data is not drawn. Names are ingested
// text and render as React text only.
import { useEffect, useState } from 'react'
import { Button } from '../../../components/ui/Button'
import type { Entity, Neighborhood, Relation } from '../../../lib/api/resources'
import { getTwin } from '../../bench/twin/twinApi'
import { selectNeighborhood, useFocusStore } from '../../workspace/focusStore'
import { ConnectionsPanel } from '../sidebar/ConnectionsPanel'
import type { FindingsBySubject } from '../useFindings'
import { SyncSection } from '../sync/SyncSection'
import { CAD_NODE_COPY } from './cadNodeCopy.constants'
import { isCadNode } from './cadNodeKind'

export interface CadNodePanelProps {
  projectId: string | null
  entity: Entity
  findings: FindingsBySubject
  onReveal: (entityId: string) => void
  /** Absent where there is no Live Bench to go to: the section is not drawn. */
  onShow?: (entity: Entity) => void
}

/** Rows Inside draws; past them the panel says how many more the Workspace holds. */
const INSIDE_MAX_ROWS = 64
/** The kinds a hardware part is (`hardware/store.py:PART_KINDS`, the server's link rule, 1.10). */
const HARDWARE_PART_KINDS: ReadonlySet<string> = new Set([
  'part',
  'component',
  'cad_part',
  'assembly'
])

interface InsideRow {
  child: Entity
  linked: boolean
}

/** The node's children by `part_of`, in the neighbourhood's edge order, each once. A child is
 *  linked by a `same_as` in the neighbourhood or, two hops out of it, by the twin read's body. */
function insideRows(
  entity: Entity,
  hood: Neighborhood | null,
  twinLinked: ReadonlySet<string>
): InsideRow[] {
  if (!hood) return []
  const byId = new Map(hood.entities.map((node) => [node.id, node]))
  const ids = new Set(
    hood.edges
      .filter((edge) => edge.type === 'part_of' && edge.to_entity_id === entity.id)
      .map((edge) => edge.from_entity_id)
  )
  return [...ids].flatMap((id) => {
    const child = byId.get(id)
    if (!child) return []
    const linked = twinLinked.has(child.id) || linkedToHardware(child.id, hood, byId)
    return [{ child, linked }]
  })
}

/** The other end of a `same_as` edge at `id` (either direction), else null. */
function sameAsOf(id: string, edge: Relation): string | null {
  if (edge.type !== 'same_as') return null
  if (edge.from_entity_id === id) return edge.to_entity_id
  return edge.to_entity_id === id ? edge.from_entity_id : null
}

/** A `same_as` neighbour that is a hardware part, not another CAD node. */
function linkedToHardware(id: string, hood: Neighborhood, byId: Map<string, Entity>): boolean {
  return hood.edges.some((edge) => {
    const other = byId.get(sameAsOf(id, edge) ?? '')
    return Boolean(other && HARDWARE_PART_KINDS.has(other.type) && !isCadNode(other))
  })
}

interface TwinFacts {
  line: string
  /** CAD nodes whose body the read links to a part this viewer may see (`linked_part_id`). */
  linked: ReadonlySet<string>
}

const NO_LINKS: ReadonlySet<string> = new Set()

/** The counts line and the linked bodies, once the twin read of this node answers; a refusal
 *  leaves both absent. */
function useTwinFacts(projectId: string | null, nodeId: string): TwinFacts | null {
  const [answer, setAnswer] = useState<({ nodeId: string } & TwinFacts) | null>(null)
  useEffect(() => {
    if (!projectId) return
    let current = true
    getTwin(projectId, [nodeId], []).then(
      (twin) => {
        const line = CAD_NODE_COPY.counts(twin.bodies.length + twin.cut, twin.joints.length)
        const linked = new Set(
          twin.bodies.filter((b) => b.linkedPartId !== null).map((b) => b.cadNodeId)
        )
        if (current) setAnswer({ nodeId, line, linked })
      },
      // The line is a fact or nothing: a refused or failed read draws no line.
      () => undefined
    )
    return () => {
      current = false
    }
  }, [projectId, nodeId])
  return answer?.nodeId === nodeId ? answer : null
}

function Inside({ rows }: { rows: readonly InsideRow[] }): React.JSX.Element {
  const more = rows.length - INSIDE_MAX_ROWS
  return (
    <section className="cad-node-sec" aria-label="Inside">
      <h3>{CAD_NODE_COPY.inside(rows.length)}</h3>
      <ul>
        {rows.slice(0, INSIDE_MAX_ROWS).map(({ child, linked }) => (
          <li key={child.id} className="cad-node-row">
            <b>{child.name}</b>
            {linked && <span className="cad-node-linked">{CAD_NODE_COPY.linkedJoint}</span>}
          </li>
        ))}
      </ul>
      {more > 0 && <p className="cad-node-more">{CAD_NODE_COPY.insideMore(more)}</p>}
    </section>
  )
}

function LiveBench({ onShow }: { onShow: () => void }): React.JSX.Element {
  return (
    <section className="cad-node-sec" aria-label="Live Bench">
      <h3>{CAD_NODE_COPY.liveBench}</h3>
      <div>
        <Button kind="soft" size="sm" onClick={onShow}>
          {CAD_NODE_COPY.show}
        </Button>
      </div>
      <p>{CAD_NODE_COPY.showLine}</p>
    </section>
  )
}

function Connections(props: CadNodePanelProps): React.JSX.Element | null {
  const status = useFocusStore((s) => s.status)
  if (status !== 'ready' && status !== 'error') return null
  return (
    <div className="cad-node-connections">
      {status === 'error' ? (
        <p className="cad-node-more">{CAD_NODE_COPY.neighbourhoodFailed}</p>
      ) : (
        <ConnectionsPanel
          entity={props.entity}
          findings={props.findings}
          onReveal={props.onReveal}
        />
      )}
    </div>
  )
}

export function CadNodePanel(props: CadNodePanelProps): React.JSX.Element {
  const { projectId, entity, onShow } = props
  const facts = useTwinFacts(projectId, entity.id)
  const counts = facts?.line ?? null
  const hood = useFocusStore(selectNeighborhood)
  const rows = insideRows(entity, hood, facts?.linked ?? NO_LINKS)
  return (
    <div className="cad-node-panel">
      <header className="cad-node-head">
        <h2>{entity.name}</h2>
        {counts && <span className="cad-node-facts">{counts}</span>}
      </header>
      <SyncSection projectId={projectId} entityId={entity.id} />
      {rows.length > 0 && <Inside rows={rows} />}
      {onShow && <LiveBench onShow={() => onShow(entity)} />}
      <Connections {...props} />
    </div>
  )
}
