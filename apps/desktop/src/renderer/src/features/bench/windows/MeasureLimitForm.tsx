/**
 * The Set limits form of a camera or lidar window (SOLUSDEV-330 P5, live-bench.md §6; decision
 * 25). The limits a part is missing come from its check: the `sensor_out_of_range` fact needs
 * `<quantity>.limit` of a stream measure, mapped to that quantity's config keys. Save reads the
 * part's config through onboarding's own route, adds each typed number under
 * `component.limits.values` with `user` provenance, and writes it back with the read version as
 * If-Match. No card is posted; nothing of the config is invented.
 */
import { useId, useState, type JSX } from 'react'
import { ApiError } from '../../../lib/api/envelope.types'
import {
  getEntityHardwareConfig,
  putEntityHardwareConfig,
  type EntityHardwareConfig
} from '../../../lib/api/hardware'
import { BENCH_COPY } from '../benchCopy.constants'
import type { MeasureLimitKey } from '../benchScreen.types'

export interface MeasureLimitClient {
  get: typeof getEntityHardwareConfig
  put: typeof putEntityHardwareConfig
}

export interface MeasureLimitFormProps {
  projectId: string
  partId: string
  /** The keys the part's check lists as unmet, in config order. */
  missing: readonly MeasureLimitKey[]
  client?: MeasureLimitClient
}

type MlfValues = Partial<Record<MeasureLimitKey, number>>
type MlfFields = Readonly<Partial<Record<MeasureLimitKey, string>>>
type MlfOutcome = 'saved' | 'conflict' | 'refused'

const MLF_CONFLICT: ReadonlySet<number> = new Set([409, 412])
/** A plain decimal number; `Infinity`, hex and the empty field are not one. */
const MLF_NUMBER = /^[-+]?(\d+\.?\d*|\.\d+)([eE][-+]?\d+)?$/
const MLF_CLIENT: MeasureLimitClient = {
  get: getEntityHardwareConfig,
  put: putEntityHardwareConfig
}

function mlfNumber(text: string | undefined): number | null {
  const trimmed = text?.trim() ?? ''
  if (!MLF_NUMBER.test(trimmed)) return null
  const value = Number(trimmed)
  return Number.isFinite(value) ? value : null
}

/** The finite numbers typed for the missing keys; an empty or non-finite field is left out. */
function mlfValues(missing: readonly MeasureLimitKey[], fields: MlfFields): MlfValues {
  return Object.fromEntries(
    missing.flatMap((key) => {
      const value = mlfNumber(fields[key])
      return value === null ? [] : [[key, value] as const]
    })
  )
}

/** The config with the values under `component.limits.values`, each marked `user`; null when the
 *  config has no component (the form invents none). */
function mlfWithLimits(
  config: EntityHardwareConfig,
  values: MlfValues
): EntityHardwareConfig | null {
  const component = config.component
  if (!component) return null
  const limits = component.limits
    ? { ...component.limits, values: { ...component.limits.values, ...values } }
    : { values: { ...values } }
  const marks = Object.fromEntries(
    Object.keys(values).map((key) => [`component.limits.values.${key}`, { by: 'user' as const }])
  )
  return {
    ...config,
    component: { ...component, limits },
    provenance: { ...config.provenance, ...marks }
  }
}

async function mlfSave(
  client: MeasureLimitClient,
  projectId: string,
  partId: string,
  values: MlfValues
): Promise<MlfOutcome> {
  try {
    const read = await client.get(projectId, partId)
    const config = read.config === null ? null : mlfWithLimits(read.config, values)
    if (config === null) return 'refused'
    await client.put(projectId, partId, config, read.version)
    return 'saved'
  } catch (error: unknown) {
    return error instanceof ApiError && MLF_CONFLICT.has(error.status) ? 'conflict' : 'refused'
  }
}

interface MlfFieldProps {
  label: string
  value: string
  onChange: (value: string) => void
}

function MlfField({ label, value, onChange }: MlfFieldProps): JSX.Element {
  const id = useId()
  return (
    <div className="bench-limits__field">
      <label htmlFor={id}>{label}</label>
      <input
        id={id}
        type="text"
        inputMode="decimal"
        autoComplete="off"
        value={value}
        onChange={(event) => onChange(event.target.value)}
      />
    </div>
  )
}

export function MeasureLimitForm(props: MeasureLimitFormProps): JSX.Element {
  const { projectId, partId, missing, client = MLF_CLIENT } = props
  const { camera } = BENCH_COPY
  const [open, setOpen] = useState(false)
  const [fields, setFields] = useState<MlfFields>({})
  const [busy, setBusy] = useState(false)
  const [outcome, setOutcome] = useState<MlfOutcome | null>(null)
  const save = async (): Promise<void> => {
    const values = mlfValues(missing, fields)
    if (Object.keys(values).length === 0) return
    setBusy(true)
    const result = await mlfSave(client, projectId, partId, values)
    setBusy(false)
    setOutcome(result)
    if (result !== 'saved') return
    setOpen(false)
    setFields({})
  }
  const close = (): void => {
    setOpen(false)
    setFields({})
  }
  return (
    <div className="bench-limits">
      {!open && (
        <button
          type="button"
          className="bench-limits__button"
          onClick={() => {
            setOpen(true)
            setOutcome(null)
          }}
        >
          {camera.setLimits}
        </button>
      )}
      {open && (
        <form
          className="bench-limits__form"
          onSubmit={(event) => {
            event.preventDefault()
            void save()
          }}
        >
          {missing.map((key) => (
            <MlfField
              key={key}
              label={camera.limitLabels[key]}
              value={fields[key] ?? ''}
              onChange={(value) => setFields((last) => ({ ...last, [key]: value }))}
            />
          ))}
          <div className="bench-limits__actions">
            <button type="submit" className="bench-limits__button" disabled={busy}>
              {camera.save}
            </button>
            <button type="button" className="bench-limits__button" onClick={close}>
              {camera.cancel}
            </button>
          </div>
        </form>
      )}
      {outcome && (
        <p className="bench-limits__note" role="status">
          {camera[outcome]}
        </p>
      )}
    </div>
  )
}
