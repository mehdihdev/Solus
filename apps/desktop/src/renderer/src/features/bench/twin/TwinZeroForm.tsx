/** The joint zero form of a bound twin body (SOLUSDEV-330 P8-21; hardware-config "Joint zero"):
 *  it reads the part's config on open and writes `twin_zero` and `twin_direction` through
 *  `twinZeroWrite`; a conflict re-reads and asks again; after a write the twin is read again
 *  (`onChanged`). A recorded session's twin never mounts it. */
import { useId, useState, type Dispatch, type JSX, type SetStateAction } from 'react'
import { getEntityHardwareConfig, putEntityHardwareConfig } from '../../../lib/api/hardware'
import type { MeasureLimitClient } from '../windows/MeasureLimitForm'
import type { JointKind, Twin, TwinBinding } from './twin.types'
import { TWIN_COPY } from './twinCopy.constants'
import {
  parseTwinZero,
  readTwinZero,
  twinZeroUnit,
  writeTwinZero,
  type TwinZeroChange,
  type TwinZeroRead
} from './twinZeroWrite'

export interface TwinZeroFormProps {
  projectId: string
  twin: Twin
  binding: TwinBinding
  /** A zero or a direction was written or cleared: the twin is read again. */
  onChanged?: () => void
  client?: MeasureLimitClient
}

interface TzfArgs extends Omit<TwinZeroFormProps, 'twin'> {
  kind: JointKind
}

const TZF_CLIENT: MeasureLimitClient = {
  get: getEntityHardwareConfig,
  put: putEntityHardwareConfig
}
const { zero: COPY } = TWIN_COPY
const TZF_NOTE = { conflict: TWIN_COPY.zero.conflict, refused: TWIN_COPY.zero.refused }

/** The form's state: open, the read, the typed fields, the note; Save, Clear and the toggle. */
/** The form's model: what `useTwinZero` hands the panel and the fields. */
interface TzfModel {
  open: boolean
  read: TwinZeroRead | null
  text: string
  setText: Dispatch<SetStateAction<string>>
  reversed: boolean
  setReversed: Dispatch<SetStateAction<boolean>>
  note: string | null
  busy: boolean
  toggle: () => void
  save: () => void
  clear: () => void
}

function useTwinZero({
  projectId,
  binding,
  kind,
  onChanged,
  client = TZF_CLIENT
}: TzfArgs): TzfModel {
  const [open, setOpen] = useState(false)
  const [read, setRead] = useState<TwinZeroRead | null>(null)
  const [text, setText] = useState('')
  const [reversed, setReversed] = useState(false)
  const [note, setNote] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const { partId } = binding
  /** Reads the config; the fields take its values unless the person's typing is kept. */
  const load = async (keepTyped: boolean): Promise<boolean> => {
    try {
      const next = await readTwinZero(client, projectId, partId)
      setRead(next)
      if (!keepTyped) setText(next.zero === null ? '' : String(next.zero))
      if (!keepTyped) setReversed(next.direction === -1)
      return true
    } catch {
      setRead(null)
      setNote(TZF_NOTE.refused)
      return false
    }
  }
  const toggle = (): void => {
    setOpen(!open)
    setNote(null)
    setRead(null)
    if (!open) void load(false)
  }
  const write = async (change: TwinZeroChange | null): Promise<void> => {
    if (!read) return
    setBusy(true)
    const outcome = await writeTwinZero(client, projectId, partId, read, change)
    const reread = outcome === 'conflict' ? await load(true) : true
    setBusy(false)
    if (outcome === 'saved') setOpen(false)
    if (outcome === 'saved') onChanged?.()
    else setNote(reread ? TZF_NOTE[outcome] : TZF_NOTE.refused)
  }
  const save = (): void => {
    const value = parseTwinZero(text, kind)
    if (value === null) setNote(TWIN_COPY.binding.zeroOutOfRange)
    else void write({ zero: value, direction: reversed ? -1 : 1 })
  }
  const clear = (): void => void write(null)
  return { open, read, text, setText, reversed, setReversed, note, busy, toggle, save, clear }
}

/** The field with its unit, the reversed box, Save and (with a key set) Clear. */
function TzfFields({ model, kind }: { model: TzfModel; kind: JointKind }): JSX.Element {
  const id = useId()
  return (
    <>
      <div className="bench-limits__field">
        <label htmlFor={id}>{COPY.title}</label>
        <input
          id={id}
          type="text"
          inputMode="decimal"
          autoComplete="off"
          value={model.text}
          onChange={(event) => model.setText(event.target.value)}
        />
        <span>{twinZeroUnit(kind)}</span>
      </div>
      <label className="bench-limits__field">
        <input
          type="checkbox"
          checked={model.reversed}
          onChange={(event) => model.setReversed(event.target.checked)}
        />
        {COPY.reversed}
      </label>
      <div className="bench-limits__actions">
        <button type="submit" className="bench-limits__button" disabled={model.busy}>
          {COPY.save}
        </button>
        {model.read?.isSet && (
          <button
            type="button"
            className="bench-limits__button"
            disabled={model.busy}
            onClick={model.clear}
          >
            {COPY.clear}
          </button>
        )}
      </div>
    </>
  )
}

function TzfPanel(props: TzfArgs & { name: string }): JSX.Element {
  const model = useTwinZero(props)
  const { open, read } = model
  return (
    <div className="bench-limits" role="group" aria-label={props.name}>
      <button
        type="button"
        className="bench-limits__button"
        aria-expanded={open}
        onClick={model.toggle}
      >
        {COPY.title}
      </button>
      {open && read && (
        <form
          className="bench-limits__form"
          onSubmit={(event) => {
            event.preventDefault()
            if (!read.repoOwned) model.save()
          }}
        >
          <p className="bench-limits__note">{COPY.line}</p>
          {read.repoOwned ? (
            <p className="bench-limits__note">{COPY.repoOwned}</p>
          ) : (
            <TzfFields model={model} kind={props.kind} />
          )}
        </form>
      )}
      {model.note && (
        <p className="bench-limits__note" role="status">
          {model.note}
        </p>
      )}
    </div>
  )
}

/** The form on a bound body whose joint the twin has; nothing on any other. */
export function TwinZeroForm({ twin, ...props }: TwinZeroFormProps): JSX.Element | null {
  const { binding } = props
  const joint = twin.joints.find((j) => j.id === binding.jointId)
  if (binding.status !== 'bound' || !joint) return null
  const name = twin.bodies.find((b) => b.cadNodeId === binding.cadNodeId)?.name ?? ''
  return <TzfPanel {...props} kind={joint.kind} name={name} />
}
