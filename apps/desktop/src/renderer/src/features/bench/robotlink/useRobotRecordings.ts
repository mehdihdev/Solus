/**
 * The recordings a crash left on a robot computer (SOLUSDEV-330 P10, spec 1.12 "Leftovers", 1.13
 * R1; decision 41, 10.7 "Caps, never auto-delete"). R1 is read once for each session that has a
 * connected robot computer, and again only when the person acted (Pull, Delete): no poll, no
 * retry. A refusal (a teammate's 404, a link not live yet) or a malformed answer shows nothing.
 * The answer is what the server sent this viewer (decision 17): their own leftovers named, the
 * rest counted. Names from a robot computer are data: React text only.
 */
import { useCallback, useEffect, useRef, useState } from 'react'
import { api, type ApiClient } from '../../../lib/api/client'
import type { SessionLink } from '../benchScreen.types'
import type { BenchLinkRow } from '../data/benchLinkRows'
import { listRobotRecordings } from './robotLinkApi'
import type { RobotRecordings } from './robotLinkWire'

const BYTES_PER_MB = 1024 * 1024
/** Below this many MB a size keeps one decimal. */
const WHOLE_MB_FROM = 10
const SSH_REF = 'ssh:'
const MONTH_WORDS = 'Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec'.split(' ')

/** `340`, `4.8`: a size in MB of 1,048,576 bytes, as the bench's other sizes. */
export function robotRecordingMb(bytes: number): string {
  const mb = bytes / BYTES_PER_MB
  return String(mb >= WHOLE_MB_FROM ? Math.round(mb) : Math.round(mb * 10) / 10)
}

const pad2 = (n: number): string => String(n).padStart(2, '0')

/** `22 Nov 09:00`, in local time; an unreadable instant is answered as it came. */
export function robotRecordingDate(iso: string): string {
  const at = new Date(iso)
  if (Number.isNaN(at.getTime())) return iso
  const time = `${pad2(at.getHours())}:${pad2(at.getMinutes())}`
  return `${at.getDate()} ${MONTH_WORDS[at.getMonth()]} ${time}`
}

/** A connected robot computer's row: an SSH brain the viewer sees, carried over UDP or SSH. */
const isComputer = (link: SessionLink): boolean =>
  link.brain_id !== null &&
  link.status === 'connected' &&
  (link.device_ref?.startsWith(SSH_REF) ?? false) &&
  (link.carrier === 'udp' || link.carrier === 'ssh')

/** Each connected robot computer's name by its brain id, as Topology names it. */
export function robotComputerNames(rows: readonly BenchLinkRow[]): ReadonlyMap<string, string> {
  const named = rows
    .map(({ link }) => link)
    .filter(isComputer)
    .map((link): [string, string] => [
      link.brain_id as string,
      link.label ?? link.device_ref ?? link.source
    ])
  return new Map(named)
}

/** The sessions with a connected robot computer, once each, in their order. */
export function robotLinkSessions(rows: readonly BenchLinkRow[]): string[] {
  const ids = rows.filter(({ link }) => isComputer(link)).map(({ sessionId }) => sessionId)
  return [...new Set(ids)]
}

export interface RobotRecordingsRead {
  /** R1's answer of each listed session that answered. */
  bySession: ReadonlyMap<string, RobotRecordings>
  /** Reads one session's R1 again: only after the person's own Pull or Delete. */
  reread: (sessionId: string) => void
}

/** The most characters of a refusal's sentence drawn. */
const REFUSAL_MAX = 300

export interface RobotAct {
  busy: boolean
  /** The server's sentence for the last refused call (bounded; React text only), else null. */
  refusal: string | null
  /** Runs the person's call unless one is running; `onDone` follows a success only. */
  run: (call: () => Promise<unknown>) => void
}

/** One robot-recording call at a time (Pull, Cancel, Delete), each the person's click. */
export function useRobotAct(onDone: () => void): RobotAct {
  const [busy, setBusy] = useState(false)
  const [refusal, setRefusal] = useState<string | null>(null)
  const held = useRef(false)
  const live = useLive()
  const run = (call: () => Promise<unknown>): void => {
    if (held.current) return
    held.current = true
    setBusy(true)
    setRefusal(null)
    const end = (words: string | null): void => {
      held.current = false
      if (!live.current) return
      setBusy(false)
      setRefusal(words)
      if (words === null) onDone()
    }
    void call().then(
      () => end(null),
      (error: unknown) => end(error instanceof Error ? error.message.slice(0, REFUSAL_MAX) : '')
    )
  }
  return { busy, refusal, run }
}

/** False once the component is gone, so a late answer sets nothing. */
function useLive(): { current: boolean } {
  const live = useRef(true)
  useEffect(() => {
    live.current = true
    return () => {
      live.current = false
    }
  }, [])
  return live
}

const without = <V>(map: ReadonlyMap<string, V>, key: string): ReadonlyMap<string, V> =>
  new Map([...map].filter(([k]) => k !== key))

export function useRobotRecordings(
  projectId: string,
  sessionIds: readonly string[],
  client: ApiClient = api
): RobotRecordingsRead {
  const [answers, setAnswers] = useState<ReadonlyMap<string, RobotRecordings>>(new Map())
  const asked = useRef<ReadonlySet<string>>(new Set())
  const live = useLive()
  const reread = useCallback(
    (sessionId: string): void => {
      const keep = (answer: RobotRecordings): void => {
        if (live.current) setAnswers((prev) => new Map([...prev, [sessionId, answer]]))
      }
      const drop = (): void => {
        if (live.current) setAnswers((prev) => without(prev, sessionId))
      }
      void listRobotRecordings(projectId, sessionId, client).then(keep, drop)
    },
    [projectId, client, live]
  )
  const key = sessionIds.join('\n')
  useEffect(() => {
    const fresh = key === '' ? [] : key.split('\n').filter((id) => !asked.current.has(id))
    asked.current = new Set([...asked.current, ...fresh])
    fresh.forEach(reread)
  }, [key, reread])
  const listed = new Set(sessionIds)
  const bySession = new Map([...answers].filter(([id]) => listed.has(id)))
  return { bySession, reread }
}
