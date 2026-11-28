// The Workspace CAD node panel's hook (SOLUSDEV-330 P8-19, spec 1.17): `NodeSidebar` routes a CAD
// node to `renderSidebar` and takes its header label from `labelOf`. "Show on Live Bench" queues
// the node as a `cad` item for the bench (it adds, never replaces) and then opens the bench, as
// the robot panel's handler does; the bench drains the queue (`useBenchHandoffs`).
import { createElement, useCallback, useMemo, type ReactNode } from 'react'
import type { Entity } from '../../../lib/api/resources'
import { useShellStore } from '../../workspace/shellStore'
import type { FindingsBySubject } from '../useFindings'
import { CadNodePanel } from './CadNodePanel'
import { cadNodeLabel, isCadNode } from './cadNodeKind'

export { cadNodeLabel, isCadNode } from './cadNodeKind'

export interface CadNodeSidebarApi {
  renderSidebar: (entity: Entity) => ReactNode
  /** The header's label for a CAD node; null for any other entity. */
  labelOf: (entity: Entity) => string | null
}

const labelOf = (entity: Entity): string | null => (isCadNode(entity) ? cadNodeLabel(entity) : null)

export function useCadNodeSidebar(
  projectId: string | null,
  findings: FindingsBySubject,
  onReveal: (entityId: string) => void,
  onOpenBench?: () => void
): CadNodeSidebarApi {
  const onShow = useMemo(
    () =>
      onOpenBench
        ? (entity: Entity): void => {
            useShellStore.getState().requestBenchAdd([{ id: entity.id, kind: 'cad' }])
            onOpenBench()
          }
        : undefined,
    [onOpenBench]
  )
  const renderSidebar = useCallback(
    (entity: Entity): ReactNode =>
      createElement(CadNodePanel, {
        key: entity.id,
        projectId,
        entity,
        findings,
        onReveal,
        onShow
      }),
    [projectId, findings, onReveal, onShow]
  )
  return useMemo(() => ({ renderSidebar, labelOf }), [renderSidebar])
}
