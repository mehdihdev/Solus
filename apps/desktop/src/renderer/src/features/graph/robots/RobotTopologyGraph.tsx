import { useCallback, useEffect, useMemo, useState } from 'react'
import {
  readHardwareTopology,
  type HardwareTopology,
  type HardwareTopologyNode
} from '../../../lib/api/hardwareTopology'
import type { Entity } from '../../../lib/api/resources'
import { useSettingsStore } from '../../../store/settingsStore'
import { cardBadge, isBoardPart } from '../navigation/cardBadge'
import { GraphNavigator, type GraphNavigatorProps } from '../navigation/GraphNavigator'
import { inGraph } from '../navigation/graphIndex'
import { useSyncMarks } from '../sync/useSyncMarks'
import { RobotWiredView } from './RobotWiredView'
import { topologyProjection } from './topologyProjection'
import { useRobotFacts, type RobotFacts } from './useRobotFacts'
import { useHardwareGeneration } from '../hardware/useHardwareGeneration'

export function RobotTopologyGraph(props: GraphNavigatorProps): React.JSX.Element {
  const { authEpoch } = useHardwareGeneration(props.projectId)
  return <TopologyGraph key={`${props.projectId}:${authEpoch}`} {...props} />
}

function useTopologies(props: GraphNavigatorProps): {
  topologies: HardwareTopology[]
  error: boolean
  loading: boolean
  setRetry: (update: (value: number) => number) => void
} {
  const [topologies, setTopologies] = useState<HardwareTopology[]>([])
  const [error, setError] = useState(false)
  const [completed, setCompleted] = useState<{
    entities: GraphNavigatorProps['entities']
    retry: number
  } | null>(null)
  const [retry, setRetry] = useState(0)
  // Hardware that is not in the graph has no card, so nothing reads how it is wired.
  const robotIds = useMemo(
    () =>
      props.entities
        .filter(
          (entity) =>
            entity.type === 'physical_robot' &&
            inGraph(entity) &&
            (!entity.project_id || entity.project_id === props.projectId)
        )
        .map((entity) => entity.id),
    [props.entities, props.projectId]
  )
  useEffect(() => {
    const controller = new AbortController()
    void Promise.allSettled(
      robotIds.map((id) => readHardwareTopology(props.projectId, id, controller.signal))
    ).then((results) => {
      if (controller.signal.aborted) return
      setTopologies(
        results.flatMap((result) => (result.status === 'fulfilled' ? [result.value] : []))
      )
      setError(results.some((result) => result.status === 'rejected'))
      setCompleted({ entities: props.entities, retry })
    })
    return () => controller.abort()
  }, [props.projectId, props.entities, robotIds, retry])
  const loading =
    robotIds.length > 0 && (completed?.entities !== props.entities || completed?.retry !== retry)
  return { topologies, error: !loading && error, loading, setRetry }
}

/** What the cards receive is memoised throughout: the live poll answers every 5 s, and an answer
 *  that changes nothing must re-render no card. */
function TopologyGraph(props: GraphNavigatorProps): React.JSX.Element {
  const { topologies, error, loading, setRetry } = useTopologies(props)
  const facts = useRobotFacts(props.projectId, props.entities, props.relations)
  const { entities, relations, renderContent: renderOther } = props
  const scopeGraph = useCallback(
    (rootId: string | null) => topologyProjection(entities, relations, topologies, rootId),
    [entities, relations, topologies]
  )
  const { edges, nodes } = useMemo(() => topologyMetadata(topologies), [topologies])
  const scopeRootIds = useMemo(
    () =>
      topologies.filter((topology) => topology.roots.length > 0).map(({ robot_id }) => robot_id),
    [topologies]
  )
  const renderContent = useCallback(
    (entity: Entity) => {
      const node = nodes.get(entity.id)
      return node ? (
        <TopologyNodeContent node={node} edges={edges.filter((edge) => edge.target === node.id)} />
      ) : (
        renderOther?.(entity)
      )
    },
    [nodes, edges, renderOther]
  )
  // B5: one badge per card; `source changed` from the sync marks (P8-34) outranks brain and live.
  const marked = useSyncMarks(props.projectId)
  const badgeFor = useCallback(
    (entity: Entity) =>
      cardBadge({
        sourceChanged: marked.has(entity.id),
        brain: entity.type === 'hardware_brain' || isBoardPart(entity),
        live: facts.live.has(entity.id)
      }),
    [facts.live, marked]
  )
  const metaFor = useCallback((entity: Entity) => facts.lines.get(entity.id), [facts.lines])
  const renderLevel = useWiredLevel(props, topologies, facts)
  return (
    <div style={{ display: 'flex', flexDirection: 'column', flex: 1, minHeight: 0, minWidth: 0 }}>
      <TopologyNotices
        loading={loading}
        error={error}
        unmapped={topologies.some((topology) => topology.nodes.length === 0)}
        onRetry={() => setRetry((value) => value + 1)}
      />
      <GraphNavigator
        {...props}
        scopeGraph={scopeGraph}
        scopeRootIds={scopeRootIds}
        renderContent={renderContent}
        badgeFor={badgeFor}
        metaFor={metaFor}
        renderLevel={renderLevel}
      />
    </div>
  )
}

/** Design B1: a robot whose topology has roots opens as wired; any other level keeps its cards. */
function useWiredLevel(
  { entities, relations, focusedId }: GraphNavigatorProps,
  topologies: HardwareTopology[],
  facts: RobotFacts
): NonNullable<GraphNavigatorProps['renderLevel']> {
  const mode = useSettingsStore((state) => state.solMode)
  return useCallback(
    (parent, nav) => {
      const topology = topologies.find(
        (item) => item.robot_id === parent.id && item.roots.length > 0
      )
      return topology ? (
        <RobotWiredView
          robot={parent}
          topology={topology}
          entities={entities}
          relations={relations}
          focusedId={focusedId}
          live={facts.live}
          line={facts.lines.get(parent.id) ?? 'robot'}
          mode={mode}
          onSelect={nav.select}
          onEnter={nav.enter}
          onBack={nav.back}
        />
      ) : null
    },
    [topologies, entities, relations, focusedId, facts, mode]
  )
}

function TopologyNotices({
  loading,
  error,
  unmapped,
  onRetry
}: {
  loading: boolean
  error: boolean
  unmapped: boolean
  onRetry: () => void
}): React.JSX.Element {
  const mode = useSettingsStore((state) => state.solMode)
  return (
    <>
      {loading && <p role="status">Loading hardware topology…</p>}
      {error && (
        <p role="alert">
          Topology unavailable.{' '}
          {mode === 'Guide'
            ? 'Your saved graph is still available. Retry to load physical connections.'
            : 'Saved graph retained.'}{' '}
          <button type="button" onClick={onRetry}>
            Retry topology
          </button>
        </p>
      )}
      {unmapped && (
        <p role="status">
          No mapped hardware topology.{' '}
          {mode === 'Guide'
            ? 'Existing parts remain available; add reviewed wiring evidence to map their connections.'
            : 'Existing parts remain available.'}
        </p>
      )}
    </>
  )
}

function TopologyNodeContent({
  node,
  edges
}: {
  node: HardwareTopologyNode
  edges: HardwareTopology['edges']
}): React.JSX.Element {
  return (
    <div className="graph-node-content">
      <p>{node.brain_kind ? `${node.brain_kind.toUpperCase()} brain` : node.role}</p>
      {node.role === 'brain' && <p>Software: {node.software ?? 'unknown'}</p>}
      <p>Channel: {node.channel ?? 'unknown'}</p>
      {node.presence && <p>{node.presence}</p>}
      {edges.map((edge) => (
        <p key={edge.id}>
          Protocol: {edge.protocol ?? 'unknown'} · Address: {edge.address ?? 'unknown'}
        </p>
      ))}
      {(node.evidence?.length ?? 0) > 0 && (
        <details>
          <summary>Show evidence</summary>
          {node.evidence?.map((item, index) => (
            <p key={index}>
              {item.by}
              {item.source ? ` · ${item.source}` : ''}
            </p>
          ))}
        </details>
      )}
    </div>
  )
}

function topologyMetadata(topologies: HardwareTopology[]): {
  edges: HardwareTopology['edges']
  nodes: Map<string, HardwareTopologyNode>
} {
  const edges = [
    ...new Map(
      topologies.flatMap((topology) => topology.edges.map((edge) => [edge.id, edge] as const))
    ).values()
  ]
  const nodes = new Map(
    topologies.flatMap((topology) => topology.nodes.map((node) => [node.id, node] as const))
  )
  return { edges, nodes }
}
