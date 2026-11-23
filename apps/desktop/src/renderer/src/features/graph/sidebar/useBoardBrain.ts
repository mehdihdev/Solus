// B4 data for one board part: loading, ready, missing (404: not theirs or no design) or error.
import { useEffect, useState } from 'react'
import { ApiError } from '../../../lib/api/envelope.types'
import { getBoard, type BoardPanel } from '../../../lib/api/hardware'

export type BoardBrainState =
  | { status: 'loading'; data: null; error: null }
  | { status: 'ready'; data: BoardPanel; error: null }
  | { status: 'missing'; data: null; error: null }
  | { status: 'error'; data: null; error: string }

const LOADING: BoardBrainState = { status: 'loading', data: null, error: null }

export function useBoardBrain(projectId: string, partId: string): BoardBrainState {
  const [loaded, setLoaded] = useState<{ key: string; state: BoardBrainState } | null>(null)
  const key = `${projectId}/${partId}`
  useEffect(() => {
    let live = true
    const done = (state: BoardBrainState): void => {
      if (live) setLoaded({ key, state })
    }
    getBoard(projectId, partId).then(
      (data) => done({ status: 'ready', data, error: null }),
      (e: unknown) =>
        done(
          e instanceof ApiError && e.status === 404
            ? { status: 'missing', data: null, error: null }
            : { status: 'error', data: null, error: e instanceof Error ? e.message : String(e) }
        )
    )
    return () => {
      live = false
    }
  }, [key, projectId, partId])
  return loaded?.key === key ? loaded.state : LOADING
}
