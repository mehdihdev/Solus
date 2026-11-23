// SOLUSDEV-326 follow-up C (5a): one line per robot whose routine the app stopped under (the API
// restarted mid-move). Solus never offers the torque-off card here: SOL does, from the thread.
import { useEffect, useState } from 'react'
import { api } from '../../lib/api/client'

interface Interrupted {
  robot_id: string
  robot_name: string
}

export function InterruptedLine({ projectId }: { projectId: string }): React.JSX.Element | null {
  const [rows, setRows] = useState<readonly Interrupted[]>([])
  useEffect(() => {
    let live = true
    api
      .request<Interrupted[]>(`/projects/${projectId}/hardware/interrupted`)
      .then((got) => live && setRows(got))
      // ponytail: a failed read draws nothing; the page reads again when it next opens.
      .catch(() => undefined)
    return () => {
      live = false
    }
  }, [projectId])

  const dismiss = (robotId: string): void => {
    api
      .request(`/projects/${projectId}/hardware/interrupted/${robotId}`, { method: 'DELETE' })
      .then(() => setRows((was) => was.filter((r) => r.robot_id !== robotId)))
      .catch(() => undefined) // the line stays; pressing Dismiss again retries
  }

  if (rows.length === 0) return null
  return (
    <div role="status" style={{ marginTop: 16 }}>
      {rows.map((row) => (
        <p
          key={row.robot_id}
          style={{ margin: '4px 0', fontSize: 13, display: 'flex', gap: 12, alignItems: 'center' }}
        >
          <span>
            {`Solus stopped while ${row.robot_name} was moving. Its motors are still holding with torque on.`}
          </span>
          <button type="button" onClick={() => dismiss(row.robot_id)}>
            Dismiss
          </button>
        </p>
      ))}
    </div>
  )
}
