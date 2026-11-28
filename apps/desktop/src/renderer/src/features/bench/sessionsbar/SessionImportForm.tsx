/**
 * The session-file import of "All sessions" (live-bench.md §11), moved here from the old Runs
 * section: a Solus session file (.json) on this computer becomes a recorded session of a saved
 * robot. The file is uploaded, then posted through `importRun`; the server's refusal is shown as
 * text. After an import the form says what was imported and empties the name and the file, so a
 * second press does not import the same file again. A recorded origin is the person's declaration; the "Synthetic fixture" origin is offered
 * in a dev build only. Names are React text only.
 */
import { useCallback, useEffect, useId, useRef, useState } from 'react'
import { Button } from '../../../components/ui/Button'
import {
  ARTIFACT_MAX_BYTES,
  listEntities,
  uploadArtifact,
  type Entity
} from '../../../lib/api/resources'
import {
  useWorkspaceSessionGeneration,
  workspaceSessionGeneration
} from '../../graph/workspaceSession'
import { BENCH_COPY } from '../benchCopy.constants'
import '../benchScreen.css'
import { importRun, type RunSummary } from '../runs/runsApi'

export interface SessionImportFormProps {
  projectId: string
  /** The session the import made: the screen reads the sessions bar again. */
  onImported?: (run: RunSummary) => void
}

type ImportOrigin = 'recorded' | 'synthetic'

/** The most saved robots one search lists. */
const ROBOT_LIMIT = 24
const NAME_MAX = 120
/** The moved form's own words (the bench copy holds the file field's label). */
const WORDS = {
  declaration:
    'Choose a session file on this computer. Recorded origin is your declaration, not verification of live hardware.',
  findRobot: 'Find run robot',
  robot: 'Run robot',
  chooseRobot: 'Choose a saved robot',
  narrow: 'Showing 24 matching robots. Narrow the search for another robot.',
  name: 'Run name',
  origin: 'Recording origin',
  recorded: 'Recorded',
  synthetic: 'Synthetic fixture',
  submit: 'Import recording',
  saving: 'Saving recording…',
  robotsFailed: 'Saved robots could not be loaded.',
  badFile: 'Choose a nonempty JSON manifest of at most 8 MiB.',
  moved: 'Workspace changed; import cancelled.',
  failed: 'The recording operation failed.'
} as const

interface SavedRobots {
  robots: Entity[]
  failed: boolean
}

interface ImportRequest {
  robotId: string
  name: string
  origin: ImportOrigin
  file: File | null
}

interface SessionImport {
  busy: boolean
  error: string
  /** The name of the session the last import made, until the next import starts; else null. */
  imported: string | null
  submit: (request: ImportRequest) => Promise<void>
}

/** A robot the person saved by hand in this project: the only kind a session file is imported to. */
function isSavedRobot(item: Entity, projectId: string): boolean {
  return (
    item.project_id === projectId &&
    item.type === 'physical_robot' &&
    item.origin === 'manual' &&
    item.source_id === null
  )
}

function useSavedRobots(projectId: string, query: string): SavedRobots {
  const [state, setState] = useState<SavedRobots>({ robots: [], failed: false })
  useEffect(() => {
    let live = true
    listEntities(projectId, { type: 'physical_robot', q: query, limit: ROBOT_LIMIT }).then(
      (rows) => {
        if (!live) return
        const robots = rows.filter((item) => isSavedRobot(item, projectId)).slice(0, ROBOT_LIMIT)
        setState({ robots, failed: false })
      },
      () => {
        if (live) setState((previous) => ({ ...previous, failed: true }))
      }
    )
    return () => {
      live = false
    }
  }, [projectId, query])
  return state
}

/** Upload the file, then import it; nothing is imported once the workspace has moved on. */
async function importFile(
  projectId: string,
  request: ImportRequest,
  current: () => boolean
): Promise<RunSummary> {
  const { file } = request
  if (!file || file.size === 0 || file.size > ARTIFACT_MAX_BYTES) throw new Error(WORDS.badFile)
  const uploaded = await uploadArtifact(projectId, file)
  if (!current()) throw new Error(WORDS.moved)
  return importRun(projectId, {
    robot_id: request.robotId,
    artifact_id: uploaded.artifact_id,
    name: request.name.trim(),
    origin: request.origin
  })
}

/** `onDone` runs after a successful import: the form empties what would import the same again. */
function useSessionImport(
  projectId: string,
  onImported: SessionImportFormProps['onImported'],
  onDone: () => void
): SessionImport {
  const generation = useWorkspaceSessionGeneration()
  const mounted = useRef(true)
  const pending = useRef(false)
  const told = useRef({ onImported, onDone })
  told.current = { onImported, onDone }
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [imported, setImported] = useState<string | null>(null)
  useEffect(() => {
    mounted.current = true
    return () => {
      mounted.current = false
    }
  }, [])
  const submit = useCallback(
    async (request: ImportRequest): Promise<void> => {
      const current = (): boolean => mounted.current && workspaceSessionGeneration() === generation
      if (pending.current || !current()) return
      pending.current = true
      setBusy(true)
      setError('')
      setImported(null)
      try {
        const run = await importFile(projectId, request, current)
        if (!current()) return
        told.current.onImported?.(run)
        told.current.onDone()
        setImported(run.name)
      } catch (cause) {
        if (current()) setError(cause instanceof Error ? cause.message : WORDS.failed)
      } finally {
        pending.current = false
        if (current()) setBusy(false)
      }
    },
    [projectId, generation]
  )
  return { busy, error, imported, submit }
}

function OriginField({
  origin,
  onChange
}: {
  origin: ImportOrigin
  onChange: (origin: ImportOrigin) => void
}): React.JSX.Element | null {
  const id = useId()
  // Read at render, so a production bundle folds the choice away.
  if (!import.meta.env.DEV) return null
  return (
    <label className="bench-import__field" htmlFor={id}>
      {WORDS.origin}
      <select
        id={id}
        value={origin}
        onChange={(event) =>
          onChange(event.target.value === 'synthetic' ? 'synthetic' : 'recorded')
        }
      >
        <option value="recorded">{WORDS.recorded}</option>
        <option value="synthetic">{WORDS.synthetic}</option>
      </select>
    </label>
  )
}

function RobotFields({
  projectId,
  robotId,
  onRobot,
  onAvailable
}: {
  projectId: string
  robotId: string
  onRobot: (robotId: string) => void
  /** Whether the chosen robot is still among the ones listed. */
  onAvailable: (available: boolean) => void
}): React.JSX.Element {
  const [query, setQuery] = useState('')
  const { robots, failed } = useSavedRobots(projectId, query)
  const findId = useId()
  const robotFieldId = useId()
  const available = robots.some((item) => item.id === robotId)
  useEffect(() => onAvailable(available), [available, onAvailable])
  return (
    <>
      <label className="bench-import__field" htmlFor={findId}>
        {WORDS.findRobot}
        <input
          id={findId}
          maxLength={NAME_MAX}
          value={query}
          onChange={(event) => {
            setQuery(event.target.value)
            onRobot('')
          }}
        />
      </label>
      <label className="bench-import__field" htmlFor={robotFieldId}>
        {WORDS.robot}
        <select id={robotFieldId} value={robotId} onChange={(event) => onRobot(event.target.value)}>
          <option value="">{WORDS.chooseRobot}</option>
          {robots.map((item) => (
            <option key={item.id} value={item.id}>
              {item.name}
            </option>
          ))}
        </select>
      </label>
      {robots.length === ROBOT_LIMIT && <p className="bench-import__note">{WORDS.narrow}</p>}
      {failed && (
        <p className="bench-import__error" role="alert">
          {WORDS.robotsFailed}
        </p>
      )}
    </>
  )
}

export function SessionImportForm({
  projectId,
  onImported
}: SessionImportFormProps): React.JSX.Element {
  const [robotId, setRobotId] = useState('')
  const [robotListed, setRobotListed] = useState(false)
  const [name, setName] = useState('')
  const [file, setFile] = useState<File | null>(null)
  const [origin, setOrigin] = useState<ImportOrigin>('recorded')
  // How many imports succeeded: the file field is drawn anew after each, so it is empty again.
  const [done, setDone] = useState(0)
  const { busy, error, imported, submit } = useSessionImport(projectId, onImported, () => {
    setName('')
    setFile(null)
    setDone((count) => count + 1)
  })
  const fileId = useId()
  const nameId = useId()
  const ready = !busy && robotListed && name.trim() !== '' && file !== null
  return (
    <div className="bench-import">
      <label className="bench-import__field" htmlFor={fileId}>
        {BENCH_COPY.sessions.importLabel}
        <input
          key={done}
          id={fileId}
          type="file"
          accept=".json,application/json"
          onChange={(event) => setFile(event.target.files?.[0] ?? null)}
        />
      </label>
      <p className="bench-import__note">{WORDS.declaration}</p>
      <RobotFields
        projectId={projectId}
        robotId={robotId}
        onRobot={setRobotId}
        onAvailable={setRobotListed}
      />
      <label className="bench-import__field" htmlFor={nameId}>
        {WORDS.name}
        <input
          id={nameId}
          maxLength={NAME_MAX}
          value={name}
          onChange={(event) => setName(event.target.value)}
        />
      </label>
      <OriginField origin={origin} onChange={setOrigin} />
      <Button
        kind="soft"
        size="sm"
        disabled={!ready}
        onClick={() => void submit({ robotId, name, origin, file })}
      >
        {WORDS.submit}
      </Button>
      {busy && (
        <p className="bench-import__note" role="status">
          {WORDS.saving}
        </p>
      )}
      {imported !== null && (
        <p className="bench-import__note" role="status">
          {BENCH_COPY.sessions.imported(imported)}
        </p>
      )}
      {error !== '' && (
        <p className="bench-import__error" role="alert">
          {error}
        </p>
      )}
    </div>
  )
}
