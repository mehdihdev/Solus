/**
 * The topics read of a converted recording (SOLUSDEV-330 P6; spec 1.15 "The topics read"), for
 * the session view's This recording and Raw channels windows and the header's `File ·` chip. Read
 * once per run, and again on demand. A 404 means the run is not a converted recording: nothing is
 * drawn. A failed read keeps the last good topics, marked stale (decision 35). The header reads
 * the file name the view's read answered, forgotten when the view goes (as the run's findings
 * count is, `sessions/openedSessionFindings.ts`).
 */
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { create } from 'zustand'
import { ApiError } from '../../../lib/api/envelope.types'
import { workspaceSessionGeneration } from '../../graph/workspaceSession'
import { useSolChatStore } from '../../sol/solChatStore'
import type { RunSummary } from '../runs/runsApi'
import { getRecordingTopics, type RecordingTopics } from './recordingApi'
import { parkedMapCards } from './recordingActions'

export interface RecordingTopicsRead {
  topics: RecordingTopics | null
  /** The last read failed: `topics` is the last good answer. */
  stale: boolean
  /** The read answered 404: the run is not a converted recording. */
  missing: boolean
  refetch: () => void
}

interface ReadState {
  runId: string | null
  topics: RecordingTopics | null
  stale: boolean
  missing: boolean
}

interface OpenedFiles {
  files: Readonly<Record<string, string>>
  say: (runId: string, fileName: string) => void
  forget: (runId: string) => void
}

const useOpenedRecordingFiles = create<OpenedFiles>()((set) => ({
  files: {},
  say: (runId, fileName) => set((s) => ({ files: { ...s.files, [runId]: fileName } })),
  forget: (runId) =>
    set((s) => ({
      files: Object.fromEntries(Object.entries(s.files).filter(([id]) => id !== runId))
    }))
}))

/** A run opened from a file: its summary's subject says its source is a recording. */
export function isConvertedRun(run: RunSummary | null): boolean {
  return run?.subject?.source === 'recording'
}

/** The file name the open view's topics read answered for `runId`, else null. */
export function useRecordingFileName(runId: string | null): string | null {
  return useOpenedRecordingFiles((s) => (runId === null ? null : (s.files[runId] ?? null)))
}

const isNotConverted = (error: unknown): boolean =>
  error instanceof ApiError && error.status === 404

const EMPTY: ReadState = { runId: null, topics: null, stale: false, missing: false }

/** A decided `[Map]` card is re-filed by a background job no live frame reports: the topics are
 *  read again at once, then every `MAPPING_REREAD_MS`, at most `MAPPING_MAX_REREADS` times, until
 *  the card's device reads mapped (finding 9 of the P6 review). Every card that leaves the store
 *  starts a fresh budget for its device (findings 1 and 9 of round 2). */
export const MAPPING_REREAD_MS = 2000
export const MAPPING_MAX_REREADS = 15

interface Decided {
  runId: string | null
  /** Bumped by every decision, so each one starts its own bounded re-reads. */
  epoch: number
  devices: readonly string[]
}

interface Parked {
  runId: string | null
  /** `cards` as the store key read them (compared, never parsed twice). */
  key: string
  cards: readonly [string, string][]
}

/** The decision count and the unmapped devices of this recording one of whose map cards left the
 *  SOL chat store (read only). A card is followed by its confirmation id, so deciding one of two
 *  cards for a device is a decision. */
function useDecidedMapDevices(
  projectId: string,
  runId: string | null,
  topics: RecordingTopics | null
): { epoch: number; devices: readonly string[] } {
  const unmapped = useMemo(
    () => (topics?.channels ?? []).filter((c) => c.partId === null).map((c) => c.deviceId),
    [topics]
  )
  const parkedKey = useSolChatStore((s) => JSON.stringify(parkedMapCards(s, projectId, unmapped)))
  const [decided, setDecided] = useState<Decided>({ runId: null, epoch: 0, devices: [] })
  // The cards seen last, adjusted while rendering (not in an effect): a card gone since is decided.
  const [before, setBefore] = useState<Parked>({ runId: null, key: '[]', cards: [] })
  if (before.runId !== runId || before.key !== parkedKey) {
    const cards = JSON.parse(parkedKey) as [string, string][]
    setBefore({ runId, key: parkedKey, cards })
    const ids = new Set(cards.map(([id]) => id))
    const left =
      before.runId === runId ? before.cards.filter(([id]) => !ids.has(id)).map(([, d]) => d) : []
    if (left.length > 0) {
      setDecided((d) => {
        const same = d.runId === runId
        return {
          runId,
          epoch: (same ? d.epoch : 0) + 1,
          devices: [...new Set([...(same ? d.devices : []), ...left])]
        }
      })
    }
  }
  if (decided.runId !== runId) return { epoch: 0, devices: [] }
  return { epoch: decided.epoch, devices: decided.devices.filter((d) => unmapped.includes(d)) }
}

/** Reads again after a decided map card while its device is unmapped, bounded (see above). */
function useMappingRereads(waitKey: string, landed: unknown, refetch: () => void): void {
  const rereads = useRef({ key: '', count: 0 })
  useEffect(() => {
    if (rereads.current.key !== waitKey) rereads.current = { key: waitKey, count: 0 }
    const { count } = rereads.current
    if (waitKey === '' || count >= MAPPING_MAX_REREADS) return
    const timer = setTimeout(
      () => {
        rereads.current = { key: waitKey, count: count + 1 }
        refetch()
      },
      count === 0 ? 0 : MAPPING_REREAD_MS
    )
    return () => clearTimeout(timer)
  }, [waitKey, landed, refetch])
}

/** The run's topics; `runId` null reads nothing (a run that is not a converted recording). */
export function useRecordingTopics(projectId: string, runId: string | null): RecordingTopicsRead {
  const [read, setRead] = useState<ReadState>(EMPTY)
  const [seq, setSeq] = useState(0)
  useEffect(() => {
    if (runId === null) return
    let live = true
    const generation = workspaceSessionGeneration()
    const current = (): boolean => live && generation === workspaceSessionGeneration()
    getRecordingTopics(projectId, runId).then(
      (topics) => {
        if (current()) setRead({ runId, topics, stale: false, missing: false })
      },
      (error: unknown) => {
        if (!current()) return
        if (isNotConverted(error)) setRead({ runId, topics: null, stale: false, missing: true })
        else
          setRead((prev) =>
            prev.runId === runId ? { ...prev, stale: prev.topics !== null } : prev
          )
      }
    )
    return () => {
      live = false
    }
  }, [projectId, runId, seq])
  const mine = read.runId === runId && runId !== null ? read : EMPTY
  const fileName = mine.topics?.fileName ?? null
  useEffect(() => {
    if (runId === null || fileName === null) return
    const { say, forget } = useOpenedRecordingFiles.getState()
    say(runId, fileName)
    return () => forget(runId)
  }, [runId, fileName])
  const refetch = useCallback(() => setSeq((n) => n + 1), [])
  const awaiting = useDecidedMapDevices(projectId, runId, mine.topics)
  const waitKey =
    awaiting.devices.length === 0 ? '' : JSON.stringify([awaiting.epoch, awaiting.devices])
  useMappingRereads(waitKey, mine, refetch)
  return { topics: mine.topics, stale: mine.stale, missing: mine.missing, refetch }
}
