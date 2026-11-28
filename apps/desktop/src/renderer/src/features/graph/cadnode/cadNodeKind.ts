// Which Workspace entity is a CAD node, and its header label (SOLUSDEV-330 P8-19, spec 1.17).
import type { Entity } from '../../../lib/api/resources'
import { CAD_NODE_COPY } from './cadNodeCopy.constants'

/** A node a CAD source synced: a connector-written mechanical part with its source. */
export function isCadNode(entity: Entity): boolean {
  return (
    entity.type === 'part' &&
    entity.domain === 'mechanical' &&
    Boolean(entity.source_id) &&
    entity.origin === 'connector'
  )
}

export function cadNodeLabel(entity: Entity): string {
  const { assembly, part } = CAD_NODE_COPY.label
  return entity.properties?.is_assembly === true ? assembly : part
}
