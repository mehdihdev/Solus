// The Sync section's hook (SOLUSDEV-330 P8-33, spec 1.24; docs/wireflows/workspace.md "Sync
// section"). One read of `GET /entities/{id}/sync` when the panel opens and again on a
// `graph.changed` frame, never polled: a mark, and a sync that cleared one, are announced by a
// `graph.changed` frame of zero counts (1.21). The desktop's frame decoder
// (`lib/api/projectEvents.ts`) carries no source id, so the hook re-reads on every such frame of
// the project, through the live key `useWorkspaceEvents` bumps for it. Each answer is held under
// the node it was read for, so a stale answer never shows on another node.
import { useCallback, useEffect, useRef, useState } from 'react'
import { ApiError } from '../../../lib/api/envelope.types'
import { useLiveRevisionSum } from '../../live/useLiveRefetch'
import { findingsLiveKey } from '../useFindings'
import {
  getSyncSection,
  postNodeSync,
  putSyncPolicy,
  type NodeSyncJob,
  type SyncPolicy,
  type SyncPolicyAnswer,
  type SyncScope,
  type SyncSectionData
} from './syncApi'

export interface SyncSectionState {
  /** Null until the read answers, and for a node the server has no Sync section for. */
  section: SyncSectionData | null
  /** False while the section shown is the last read, its re-read having failed. */
  current: boolean
  /** When the section shown was read (ms since the epoch); 0 before any. */
  readAt: number
  /** The node sync this panel queued, until the next re-read. */
  job: NodeSyncJob | null
  /** A refused write's message, for the panel's slot. */
  refusal: string | null
  busy: boolean
  syncNode: (scope: SyncScope) => void
  setPolicy: (policy: SyncPolicy) => void
}

interface Keyed<T> {
  key: string
  value: T
}

/** A section as read for one node. */
interface SectionRead extends Keyed<SyncSectionData | null> {
  /** False when the last re-read failed and this is the read before it. */
  current: boolean
  /** When it was read (ms since the epoch): the status's `… ago` counts from it. */
  at: number
}

const NOT_FOUND = 404
const messageOf = (error: unknown): string => (error instanceof Error ? error.message : '')
const held = <T>(state: Keyed<T> | null, key: string, empty: T): T =>
  state?.key === key ? state.value : empty

/** A refused read: a node with no Sync section (404) draws none; any other failure (a 5xx, a
 *  429, the network, an answer the decoder refused) keeps the last section read for this node,
 *  marked not current, so an open review stays mounted; with none read yet there is none. */
function afterRefusal(previous: SectionRead | null, key: string, error: unknown): SectionRead {
  const gone = error instanceof ApiError && error.status === NOT_FOUND
  if (gone || previous?.key !== key || previous.value === null) {
    return { key, value: null, current: true, at: 0 }
  }
  return { ...previous, current: false }
}

/** A fresh section holding the written policy; another node's section is left as it is. */
function withPolicy(
  previous: SectionRead | null,
  key: string,
  answer: SyncPolicyAnswer
): SectionRead | null {
  if (previous?.key !== key || previous.value === null) return previous
  const value = {
    ...previous.value,
    sync_policy: answer.policy,
    policy_default: answer.policy_default
  }
  return { ...previous, value }
}

export function useSyncSection(projectId: string | null, entityId: string): SyncSectionState {
  const key = `${projectId ?? ''}|${entityId}`
  // `graph.changed` bumps this key (`useWorkspaceEvents.dispatchFrame`); no new frame type.
  const revision = useLiveRevisionSum([projectId ? findingsLiveKey(projectId) : null])
  const [section, setSection] = useState<SectionRead | null>(null)
  const [job, setJob] = useState<Keyed<NodeSyncJob | null> | null>(null)
  const [refusal, setRefusal] = useState<Keyed<string | null> | null>(null)
  const [busy, setBusy] = useState(false)
  const posting = useRef(false)

  useEffect(() => {
    if (!projectId) return
    let live = true
    getSyncSection(projectId, entityId).then(
      (value) => {
        if (!live) return
        setSection({ key, value, current: true, at: Date.now() })
        setJob(null)
      },
      (error: unknown) => {
        if (live) setSection((previous) => afterRefusal(previous, key, error))
      }
    )
    return () => {
      live = false
    }
  }, [projectId, entityId, key, revision])

  const shown = held(section, key, null)
  const mine = section?.key === key ? section : null
  const queued = held(job, key, null)
  const refuse = useCallback(
    (error: unknown) => setRefusal({ key, value: messageOf(error) || null }),
    [key]
  )

  const syncNode = useCallback(
    (scope: SyncScope): void => {
      if (!projectId || posting.current || queued !== null) return
      posting.current = true
      setBusy(true)
      setRefusal(null)
      postNodeSync(projectId, entityId, scope)
        .then((value) => setJob({ key, value }), refuse)
        .finally(() => {
          posting.current = false
          setBusy(false)
        })
    },
    [projectId, entityId, key, queued, refuse]
  )

  const setPolicy = useCallback(
    (policy: SyncPolicy): void => {
      if (!projectId || !shown) return
      setRefusal(null)
      putSyncPolicy(projectId, shown.source_id, shown.unit.key, policy).then(
        (answer) => setSection((previous) => withPolicy(previous, key, answer)),
        refuse
      )
    },
    [projectId, key, shown, refuse]
  )

  return {
    section: shown,
    current: mine?.current ?? true,
    readAt: mine?.at ?? 0,
    job: queued,
    refusal: held(refusal, key, null),
    busy,
    syncNode,
    setPolicy
  }
}
