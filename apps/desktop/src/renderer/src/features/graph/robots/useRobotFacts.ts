// SOLUSDEV-326 P4: what the canvas says about hardware, from what is true now.
// - live: telemetry the API saw in the last 15 s (GET /bench/telemetry-devices, read only through
//   the Live Bench's useExternalBenchDevices, and only while a robot in the graph is in the
//   snapshot). An entity no connector owns is live when its source key, or one of its
//   `ref_aliases`, streamed; a robot is live when it is, or when a part it contains is.
// - a robot's line: "robot · N parts · <status>". N is the parts it contains in the snapshot;
//   the status is the Hardware page's derivation (partsModel), from the shell's one copy of the
//   device rows (never a second subscription) and the machine nodes' memory.
import { useMemo } from 'react'
import type { DetectedDeviceOut } from '../../../lib/api/hardware'
import type { Entity, Relation } from '../../../lib/api/resources'
import { useExternalBenchDevices } from '../../bench/useExternalBenchDevices'
import { useDeviceStore } from '../../hardware/deviceStore'
import { robotRows } from '../../hardware/partsModel'
import { statusLabel } from '../../hardware/partStatus'
import { inGraph } from '../navigation/graphIndex'
import { childrenOf } from '../sidebar/useRobotSidebar'

export interface RobotFacts {
  /** The ids of the entities that stream now. */
  live: ReadonlySet<string>
  /** Robot id → its card's meta line. */
  lines: ReadonlyMap<string, string>
}

interface RobotFactsInput {
  entities: readonly Entity[]
  relations: readonly Relation[]
  devices: readonly DetectedDeviceOut[]
  left: readonly DetectedDeviceOut[]
  streaming: readonly string[]
}

const NO_DEVICES: readonly DetectedDeviceOut[] = []
const isRobotInGraph = (entity: Entity): boolean =>
  entity.type === 'physical_robot' && inGraph(entity)

function aliases(entity: Entity): string[] {
  const refs: unknown = entity.properties?.ref_aliases
  return Array.isArray(refs) ? refs.filter((ref): ref is string => typeof ref === 'string') : []
}

/** Only hardware streams: a connector's entity never does, whatever its source key. */
function streams(entity: Entity, seen: ReadonlySet<string>): boolean {
  if (entity.source_id) return false
  return [entity.source_key, ...aliases(entity)].some((ref) => !!ref && seen.has(ref))
}

export function robotFacts({
  entities,
  relations,
  devices,
  left,
  streaming
}: RobotFactsInput): RobotFacts {
  const seen = new Set(streaming)
  const live = new Set(entities.filter((entity) => streams(entity, seen)).map(({ id }) => id))
  const machines = entities.filter((entity) => entity.type === 'machine')
  const lines = new Map<string, string>()
  for (const robot of entities.filter(isRobotInGraph)) {
    const parts = childrenOf(robot.id, entities, relations)
    if (parts.some((part) => live.has(part.id))) live.add(robot.id)
    const count = parts.length === 1 ? '1 part' : `${parts.length} parts`
    const { status } = robotRows(robot, parts, machines, devices, left)
    lines.set(robot.id, `robot · ${count} · ${statusLabel(status).toLowerCase()}`)
  }
  return { live, lines }
}

export function useRobotFacts(
  projectId: string,
  entities: readonly Entity[],
  relations: readonly Relation[]
): RobotFacts {
  const mine = useDeviceStore((state) => state.projectId === projectId)
  const devices = useDeviceStore((state) => state.devices)
  const left = useDeviceStore((state) => state.left)
  // One string per answer: a poll that says the same keeps the same facts.
  const streaming = useExternalBenchDevices(projectId, entities.some(isRobotInGraph)).join('\n')
  return useMemo(
    () =>
      robotFacts({
        entities,
        relations,
        devices: mine ? devices : NO_DEVICES,
        left: mine ? left : NO_DEVICES,
        streaming: streaming ? streaming.split('\n') : []
      }),
    [entities, relations, mine, devices, left, streaming]
  )
}
