// What the robot side panel can prove (SOLUSDEV-326 P4, Design B1): the parts the robot
// `contains` directly from the graph snapshot alone, and four per-robot reads — pending link
// suggestions, the robot's config (who calibrated what), its own .solus hardware entry, and its
// topology (the brains) — cached per robot for the life of one snapshot, so selecting never
// refetches and a revision bump is the only refresh.
import { useEffect, useState } from 'react'
import {
  getEntityHardwareConfig,
  getHardwareConfig,
  listHardwareSuggestions,
  type EntityHardwareConfigOut,
  type HardwareConfig,
  type HardwareSuggestion
} from '../../../lib/api/hardware'
import { readHardwareTopology } from '../../../lib/api/hardwareTopology'
import type { Entity, Relation } from '../../../lib/api/resources'
import { wiredColumns } from '../robots/wiredLayout'

export function childrenOf(
  id: string,
  entities: readonly Entity[],
  relations: readonly Relation[]
): Entity[] {
  const ids = new Set(
    relations
      .filter((edge) => edge.type === 'contains' && edge.from_entity_id === id)
      .map((edge) => edge.to_entity_id)
  )
  return entities.filter((entity) => ids.has(entity.id))
}

export interface RobotReads {
  identityNote?: string
  suggestions: HardwareSuggestion[]
  /** The robot's own .solus / environment / hardware entry. */
  config: { entryId: string; version: number } | null
  /** Provenance `by` of each calibrated part's calibration, distinct; null when no part is
   *  calibrated. */
  calibration: string[] | null
  /** The wired view's brains column (wiredColumns); null when the topology read failed. */
  brains: number | null
}

/** Calibrated means measured: the repo layer's empty calibration has no range. */
const hasRange = (values: unknown): boolean => {
  const { range_min, range_max } = (values ?? {}) as Record<string, unknown>
  return typeof range_min === 'number' && typeof range_max === 'number'
}

export function calibrationOf(config: HardwareConfig): string[] | null {
  const calibrated = Object.entries(config.parts ?? {})
    .filter(([, part]) => hasRange(part.calibration?.values))
    .map(([id]) => `parts.${id}`)
  if (calibrated.length === 0) return null
  const records = Object.entries(config.provenance ?? {}).filter(([path]) =>
    calibrated.some((part) => path === part || path.startsWith(`${part}.calibration`))
  )
  return [...new Set(records.map(([, record]) => record.by))]
}

/** A brain known only by its USB port position (binding `port-<location>`, device ref
 *  `usb:port-<location>`) stays this robot's only while it stays in that port. */
function portNote(own: EntityHardwareConfigOut): string {
  const byPort = (own.config?.identity ?? []).some(
    (brain) => brain.binding?.kind === 'usb_serial' && brain.binding.binding.startsWith('port-')
  )
  return byPort ? 'identity from the USB port — keep it in this port' : ''
}

function entryOf(own: EntityHardwareConfigOut): RobotReads['config'] {
  return own.entry_id === null ? null : { entryId: own.entry_id, version: own.version }
}

const value = <T>(result: PromiseSettledResult<T>): T | null =>
  result.status === 'fulfilled' ? result.value : null

async function readRobot(projectId: string, robotId: string): Promise<RobotReads> {
  const settled = await Promise.allSettled([
    listHardwareSuggestions(projectId),
    getHardwareConfig(projectId, robotId),
    getEntityHardwareConfig(projectId, robotId),
    readHardwareTopology(projectId, robotId)
  ])
  const config = value(settled[1])
  const own = value(settled[2])
  const topology = value(settled[3])
  return {
    suggestions: (value(settled[0]) ?? []).filter(
      (suggestion) => suggestion.candidate_robot_id === robotId
    ),
    calibration: config && calibrationOf(config.config),
    config: own && entryOf(own),
    identityNote: own ? portNote(own) : '',
    brains: topology && [...wiredColumns(topology).values()].filter((col) => col === 1).length
  }
}

// Keyed by the snapshot's entity array: a new snapshot is a new (empty) cache, and the old
// one dies with the array — nothing outlives a project switch or a sign-out.
const CACHE = new WeakMap<readonly Entity[], Map<string, Promise<RobotReads>>>()

function cachedRead(
  projectId: string,
  robot: Entity,
  entities: readonly Entity[]
): Promise<RobotReads> {
  const perSnapshot = CACHE.get(entities) ?? new Map<string, Promise<RobotReads>>()
  CACHE.set(entities, perSnapshot)
  const hit = perSnapshot.get(robot.id)
  if (hit) return hit
  const read = readRobot(projectId, robot.id)
  perSnapshot.set(robot.id, read)
  return read
}

interface Stored {
  robotId: string
  reads: RobotReads
}

/** The reads for one robot, or null while they are unknown; offline reads nothing. */
export function useRobotReads(
  projectId: string,
  robot: Entity,
  online: boolean,
  entities: readonly Entity[]
): RobotReads | null {
  const [stored, setStored] = useState<Stored | null>(null)
  useEffect(() => {
    if (!online) return
    let live = true
    void cachedRead(projectId, robot, entities).then((reads) => {
      if (live) setStored({ robotId: robot.id, reads })
    })
    return () => {
      live = false
    }
  }, [projectId, robot, online, entities])
  // The last reads stay up while a newer snapshot's read is pending: dropping them would
  // unmount an open Config editor and lose its unsaved draft on every graph refresh.
  return online && stored?.robotId === robot.id ? stored.reads : null
}
