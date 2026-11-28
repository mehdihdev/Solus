/**
 * The add menu's CAD rows (live-bench.md §7): `GET /bench/cad-nodes` of the open project. One read
 * when the menu opens, then the menu's search through the read's `q`, debounced 250 ms, with at
 * most one read in flight: words typed while one is out wait for its answer, and only the newest
 * are sent. A failed read answers no rows (no rows, no CAD rows); the next words read again.
 */
import { useEffect, useRef, useState } from 'react'
import { getCadNodes } from '../twin/twinApi'
import type { CadNodeRow, CadNodes } from '../twin/twin.types'

/** How long the search waits for the typing to stop before it reads. */
export const CAD_MENU_DEBOUNCE_MS = 250

export type CadNodesRead = (projectId: string, query: string) => Promise<CadNodes>

const NO_ROWS: readonly CadNodeRow[] = []

/** What a read is sent to: the project open now and its reader. */
interface CadReadSource {
  projectId: string | null
  read: CadNodesRead
}

/** One read in flight at most: `ask` sends now, or keeps the newest words for when it ends. */
class CadReadQueue {
  private busy = false
  private pending: string | null = null
  private open = true

  constructor(
    private source: CadReadSource,
    private readonly settle: (rows: readonly CadNodeRow[]) => void
  ) {}

  /** The project and reader the next read goes to (the newest render's). */
  use(source: CadReadSource): void {
    this.source = source
  }

  private async send(query: string): Promise<readonly CadNodeRow[]> {
    const { projectId, read } = this.source
    return projectId === null ? NO_ROWS : (await read(projectId, query)).nodes
  }

  readonly ask = (query: string): void => {
    if (!this.open) return
    if (this.busy) {
      this.pending = query
      return
    }
    this.busy = true
    this.send(query)
      .then(
        (rows) => this.answer(rows),
        () => this.answer(NO_ROWS)
      )
      .finally(() => this.next())
  }

  /** The menu mounted (again, under StrictMode): answers count. */
  start(): void {
    this.open = true
  }

  /** The menu closed: no answer is shown and nothing more is sent. */
  stop(): void {
    this.open = false
    this.pending = null
  }

  private answer(rows: readonly CadNodeRow[]): void {
    if (this.open) this.settle(rows)
  }

  private next(): void {
    this.busy = false
    const query = this.pending
    this.pending = null
    if (query !== null) this.ask(query)
  }
}

function useCadReadQueue(
  projectId: string | null,
  read: CadNodesRead,
  setRows: (rows: readonly CadNodeRow[]) => void
): CadReadQueue {
  const [queue] = useState(() => new CadReadQueue({ projectId, read }, setRows))
  useEffect(() => {
    queue.use({ projectId, read })
  }, [queue, projectId, read])
  useEffect(() => {
    queue.start()
    return () => queue.stop()
  }, [queue])
  return queue
}

/** The CAD rows for the menu's search words; empty with no project, before the first answer and
 *  after a failed read. */
export function useCadMenuRows(
  projectId: string | null,
  query: string,
  read: CadNodesRead = getCadNodes
): readonly CadNodeRow[] {
  const [rows, setRows] = useState<readonly CadNodeRow[]>(NO_ROWS)
  const queue = useCadReadQueue(projectId, read, setRows)
  const wanted = query.trim()
  const opened = useRef(false)
  useEffect(() => {
    if (projectId === null) return
    // The read at open goes at once; the search waits for the typing to stop.
    const delay = opened.current ? CAD_MENU_DEBOUNCE_MS : 0
    opened.current = true
    const timer = setTimeout(() => queue.ask(wanted), delay)
    return () => clearTimeout(timer)
  }, [projectId, wanted, queue])
  return rows
}
