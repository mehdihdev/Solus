/**
 * The twin's pin (SOLUSDEV-330 P8, spec 1.14): the server never sees the bench layout, so the
 * bench pins the twin of one of the person's own runs while it runs (started from the header or
 * by SOL alike), once at start and again when its roots or parts change, at most 16 times a run.
 * A refusal says nothing: the run then draws today's geometry, with `TWIN_COPY.noPin`. A recorded
 * run's twin is read from its pin, else from the live copy of the run's parts.
 */
import { useEffect, useRef, useState } from 'react'
import { runningRecording } from '../actions/useBenchRecording'
import { useBenchSessionListStore } from '../data/benchSessionListStore'
import type { Twin } from './twin.types'
import { getRunTwin, getTwin, putRunTwin } from './twinApi'

/** The server's bound on the pins of one run (`PIN_PUTS_PER_RUN`, spec 1.2). */
const PUTS_PER_RUN = 16
/** The parts one twin read is sent (spec 1.2). */
const MAX_PARTS = 64

interface Sent {
  runId: string | null
  key: string | null
  puts: number
}

interface PinRequest {
  roots: string[]
  parts: string[]
}

export interface RunTwin {
  /** The pinned twin, else today's twin of the run's parts; null before the read or on a failure. */
  twin: Twin | null
  /** True when `twin` is the run's own pin: its meshes are read with the run's id. */
  pinned: boolean
}

const NO_RUN_TWIN: RunTwin = { twin: null, pinned: false }

/** The person's own running recording in this project's session list, as the bench last read it. */
function useOwnRunId(projectId: string): string | null {
  const kept = useBenchSessionListStore((state) => state.kept)
  if (kept === null || kept.scope.projectId !== projectId) return null
  return runningRecording(kept.sessions)?.runId ?? null
}

/** True when this request is to be sent: a new run, or new roots or parts, under the run's bound. */
function shouldPut(sent: Sent, runId: string, key: string): boolean {
  if (sent.runId !== runId) return true
  return sent.key !== key && sent.puts < PUTS_PER_RUN
}

export function useTwinPin(
  projectId: string,
  roots: readonly string[],
  parts: readonly string[],
  /** The twin read has at least one root: with none there is nothing to pin. */
  hasRoot: boolean
): void {
  const runId = useOwnRunId(projectId)
  const key = JSON.stringify({ roots, parts })
  const sent = useRef<Sent>({ runId: null, key: null, puts: 0 })
  useEffect(() => {
    if (runId === null || !hasRoot || !shouldPut(sent.current, runId, key)) return
    const puts = sent.current.runId === runId ? sent.current.puts : 0
    sent.current = { runId, key, puts: puts + 1 }
    const request = JSON.parse(key) as PinRequest
    putRunTwin(projectId, runId, request.roots, request.parts).catch(() => undefined)
  }, [projectId, runId, key, hasRoot])
}

/** The run's pin, else (404) today's twin of its parts. */
async function readRunTwin(projectId: string, runId: string, parts: string[]): Promise<RunTwin> {
  const pinned = await getRunTwin(projectId, runId)
  if (pinned !== null) return { twin: pinned, pinned: true }
  return { twin: await getTwin(projectId, [], parts), pinned: false }
}

/** A recorded run's twin, read once its parts are known (and again only if they change). */
export function useRunTwin(
  projectId: string,
  runId: string,
  parts: readonly string[],
  ready: boolean
): RunTwin {
  const [read, setRead] = useState<RunTwin>(NO_RUN_TWIN)
  const key = JSON.stringify([...new Set(parts)].slice(0, MAX_PARTS))
  useEffect(() => {
    if (!ready) return
    let live = true
    readRunTwin(projectId, runId, JSON.parse(key) as string[]).then(
      (next) => {
        if (live) setRead(next)
      },
      () => undefined
    )
    return () => {
      live = false
    }
  }, [projectId, runId, key, ready])
  return read
}
