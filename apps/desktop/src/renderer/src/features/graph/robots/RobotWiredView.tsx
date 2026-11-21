// SOLUSDEV-326 P4 (Design B1): the opened robot, drawn as wired. It replaces the robot's own
// navigator level; a brain or bus opens its card level on double-click (or →). Every name here
// comes from a connector or a device, so all of it renders as text.
//
// A wired node is not a card: it carries no `data-node-id` and no `graph-node*` class, because
// the navigator's wheel, fit and focus code treat those as cards.
import { useMemo } from 'react'
import type { HardwareTopology, HardwareTopologyNode } from '../../../lib/api/hardwareTopology'
import type { Entity, Relation } from '../../../lib/api/resources'
import type { SolMode } from '../../../store/settingsStore'
import { navigateCardKey } from '../navigation/GraphCard'
import { designLinks, wiredLayout, type DesignLink, type WiredNode } from './wiredLayout'
import './robots.css'

export interface RobotWiredViewProps {
  robot: Entity
  topology: HardwareTopology
  entities: readonly Entity[]
  relations: readonly Relation[]
  focusedId: string | null
  /** The ids that stream now. */
  live: ReadonlySet<string>
  /** The robot's own line: "robot · N parts · <status>". */
  line: string
  mode: SolMode
  onSelect: (entity: Entity) => void
  onEnter: (entity: Entity) => void
  /** ← on any node: up one level, as on a card. */
  onBack: () => void
}

const KIND = new Map([
  ['host', 'host brain'],
  ['onboard', 'robot computer'],
  ['mcu', 'MCU']
])
const CHANNEL = new Map([
  ['usb_serial', 'USB'],
  ['usb_can', 'CAN over USB'],
  ['ble', 'Bluetooth LE'],
  ['bt_classic', 'Bluetooth'],
  ['wifi', 'Wi-Fi'],
  ['ethernet', 'Ethernet'],
  ['ros2', 'ROS 2'],
  ['ssh', 'SSH']
])

function brainLine({ brain_kind, channel }: HardwareTopologyNode): string {
  const how = channel ? (CHANNEL.get(channel) ?? channel) : null
  return [KIND.get(brain_kind ?? '') ?? 'endpoint', how].filter(Boolean).join(' · ')
}

function partLine(node: HardwareTopologyNode, entity: Entity | undefined, address: string): string {
  const model = entity?.properties?.model
  const known = [typeof model === 'string' ? model : '', address].filter(Boolean).join(' · ')
  return known || node.presence || 'part'
}

interface Drawn {
  item: WiredNode
  entity: Entity | undefined
  subtitle: string
}

/** Each node with the entity it selects and its second line. */
function useDrawn(
  { robot, topology, entities, line }: RobotWiredViewProps,
  layout: ReturnType<typeof wiredLayout>
): Drawn[] {
  return useMemo(() => {
    const byId = new Map(entities.map((entity) => [entity.id, entity]))
    const names = new Map(topology.nodes.map((node) => [node.id, node.name]))
    const subtitle = ({ id, node }: WiredNode): string => {
      if (!node) return line
      if (node.role === 'brain') return brainLine(node)
      if (node.role !== 'bus') {
        const address = topology.edges.find((edge) => edge.target === id)?.address
        return partLine(node, byId.get(id), address ?? '')
      }
      const parent = names.get(layout.paths.find((path) => path.to === id)?.from ?? '')
      return parent ? `bus on ${parent}` : 'bus'
    }
    return layout.nodes.map((item) => ({
      item,
      entity: item.node ? byId.get(item.id) : robot,
      subtitle: subtitle(item)
    }))
  }, [robot, topology, entities, line, layout])
}

function WiredNodeButton({
  drawn: { item, entity, subtitle },
  pressed,
  live,
  onSelect,
  onEnter,
  onBack
}: {
  drawn: Drawn
  pressed: boolean
  live: boolean
  onSelect: (entity: Entity) => void
  onEnter: (entity: Entity) => void
  onBack: () => void
}): React.JSX.Element {
  // The robot is the level you are in: only what hangs off it opens.
  const enter = entity && item.column > 0 ? (): void => onEnter(entity) : undefined
  return (
    <button
      type="button"
      className="robot-wired-node"
      data-column={item.column}
      data-testid={`wired-node-${item.id}`}
      aria-label={`Select ${item.name}`}
      aria-pressed={pressed}
      title={item.name}
      style={{ left: item.x, top: item.y }}
      disabled={!entity}
      onClick={() => entity && onSelect(entity)}
      onDoubleClick={enter}
      onKeyDown={(event) => navigateCardKey(event, () => enter?.(), onBack)}
    >
      <span className="robot-wired-title">
        <i className="robot-wired-dot" aria-hidden="true" />
        <b>{item.name}</b>
        {live && (
          <span className="graph-card-badge" data-badge="live">
            live
          </span>
        )}
      </span>
      <span className="robot-wired-sub">{subtitle}</span>
    </button>
  )
}

function DesignLinks({
  links,
  onSelect
}: {
  links: DesignLink[]
  onSelect: (entity: Entity) => void
}): React.JSX.Element | null {
  if (links.length === 0) return null
  return (
    <section className="robot-wired-links" aria-label="Design nodes it links to">
      <h3>Design nodes it links to</h3>
      <div>
        {links.map(({ entity, words }) => (
          <button
            key={entity.id}
            type="button"
            data-domain={entity.domain}
            onClick={() => onSelect(entity)}
          >
            <span className="robot-wired-title">
              <i className="graph-domain-dot" aria-hidden="true" />
              <b>{entity.name}</b>
            </span>
            <span className="robot-wired-sub">{words}</span>
          </button>
        ))}
      </div>
    </section>
  )
}

export function RobotWiredView(props: RobotWiredViewProps): React.JSX.Element {
  const { robot, topology, entities, relations, focusedId, live, mode, onSelect, onEnter } = props
  const layout = useMemo(() => wiredLayout(topology, robot.name), [topology, robot.name])
  const drawn = useDrawn(props, layout)
  const links = useMemo(
    () =>
      designLinks(new Set([robot.id, ...topology.nodes.map(({ id }) => id)]), entities, relations),
    [robot.id, topology, entities, relations]
  )
  const size = { width: layout.width, height: layout.height }
  return (
    <div className="robot-wired" role="group" aria-label={`${robot.name} as wired`}>
      <p className="robot-wired-legend">
        <b>{robot.name}, as wired</b>
        <span>robot · brains · endpoints and buses · parts</span>
      </p>
      <div className="robot-wired-diagram" style={size}>
        <svg aria-hidden="true" {...size}>
          {layout.paths.map((path) => (
            <path
              key={`${path.from}>${path.to}`}
              data-from={path.from}
              data-to={path.to}
              d={path.d}
            />
          ))}
        </svg>
        {drawn.map((node) => (
          <WiredNodeButton
            key={node.item.id}
            drawn={node}
            pressed={focusedId === node.item.id}
            live={node.item.column === 3 && live.has(node.item.id)}
            onSelect={onSelect}
            onEnter={onEnter}
            onBack={props.onBack}
          />
        ))}
      </div>
      <DesignLinks links={links} onSelect={onSelect} />
      {mode === 'Guide' && (
        <p className="robot-wired-note">
          Taken from what was onboarded. A part on two brains gets a line from each.
        </p>
      )}
    </div>
  )
}
