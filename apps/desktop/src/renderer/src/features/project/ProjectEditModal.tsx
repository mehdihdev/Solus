// Edit-project modal (SOLUSDEV-164): rename and re-describe a project from its
// Overview hub. Mirrors the workspace NameModal contract (onSubmit resolves
// true to close, false to keep open with an error) but adds a description
// field. Reuses the shared modal chrome so Home/Team/Overview look identical.
// SOLUSDEV-326 adds the project's ROS 2 settings (domain ID, middleware): only
// the keys the user changed are submitted, and a cleared one is sent as null.
import { useState } from 'react'
import { Button } from '../../components/ui/Button'
import { Spinner } from '../../components/ui/Spinner'
import type { ProjectSettings } from '../../lib/api/resources'
import { ModalShell, MODAL_INPUT_STYLE } from '../workspace/modals'

type RosMiddleware = NonNullable<ProjectSettings['ros_middleware']>

const ROS_DOMAIN_MAX = 232
const ROS_MIDDLEWARES: Record<RosMiddleware, string> = {
  rmw_fastrtps_cpp: 'Fast DDS',
  rmw_cyclonedds_cpp: 'Cyclone DDS',
  rmw_connextdds: 'Connext',
  rmw_zenoh_cpp: 'Zenoh'
}
const DOMAIN_ERROR = `Domain ID must be a whole number from 0 to ${ROS_DOMAIN_MAX}.`
const SAVE_ERROR = "Couldn't save your changes. Check your access and try again."
const LABEL_STYLE: React.CSSProperties = { display: 'block', fontSize: 11.5, color: 'var(--mut)' }
const ROS_INPUT_STYLE: React.CSSProperties = { ...MODAL_INPUT_STYLE, marginTop: 4 }

/** '' = the ROS default (null); anything but digits within 0–232 is refused (undefined). */
function parseDomain(text: string): number | null | undefined {
  const trimmed = text.trim()
  if (trimmed === '') return null
  if (!/^\d+$/.test(trimmed)) return undefined
  const value = Number(trimmed)
  return value <= ROS_DOMAIN_MAX ? value : undefined
}

/** Only the keys that differ from the project's current settings; undefined when none do. */
function changedSettings(
  initial: ProjectSettings,
  domain: number | null,
  middleware: RosMiddleware | null
): ProjectSettings | undefined {
  const changed: ProjectSettings = {
    ...(domain !== (initial.ros_domain_id ?? null) && { ros_domain_id: domain }),
    ...(middleware !== (initial.ros_middleware ?? null) && { ros_middleware: middleware })
  }
  return Object.keys(changed).length > 0 ? changed : undefined
}

export interface ProjectEditModalProps {
  initialName: string
  initialDescription: string
  initialSettings?: ProjectSettings
  onClose: () => void
  /**
   * Resolve true on success (modal closes) or false to keep it open with an
   * error. `settings` holds only the changed ROS 2 keys (null = cleared).
   */
  onSubmit: (name: string, description: string, settings?: ProjectSettings) => Promise<boolean>
}

export function ProjectEditModal({
  initialName,
  initialDescription,
  initialSettings = {},
  onClose,
  onSubmit
}: ProjectEditModalProps): React.JSX.Element {
  const [name, setName] = useState(initialName)
  const [description, setDescription] = useState(initialDescription)
  const [domain, setDomain] = useState(String(initialSettings.ros_domain_id ?? ''))
  const [middleware, setMiddleware] = useState<RosMiddleware | ''>(
    initialSettings.ros_middleware ?? ''
  )
  // The diff baseline is what the fields were filled from: a live reload of
  // the project must not turn an untouched (now stale) field into a "change".
  const [baseline] = useState(initialSettings)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const submit = async (): Promise<void> => {
    if (!name.trim()) return
    const domainId = parseDomain(domain)
    if (domainId === undefined) return setError(DOMAIN_ERROR)
    setBusy(true)
    setError(null)
    const settings = changedSettings(baseline, domainId, middleware || null)
    const ok = await onSubmit(name.trim(), description.trim(), settings)
    if (ok) return onClose()
    setBusy(false)
    setError(SAVE_ERROR)
  }

  return (
    <ModalShell onClose={onClose}>
      <div style={{ fontSize: 16, fontWeight: 600 }}>Edit project</div>
      <input
        aria-label="Project name"
        value={name}
        onChange={(e) => setName(e.target.value)}
        placeholder="Project name"
        autoFocus
        onKeyDown={(e) => e.key === 'Enter' && void submit()}
        style={MODAL_INPUT_STYLE}
      />
      <textarea
        aria-label="Description"
        value={description}
        onChange={(e) => setDescription(e.target.value)}
        placeholder="What is this robot? (optional)"
        rows={3}
        style={{ ...MODAL_INPUT_STYLE, resize: 'vertical', lineHeight: 1.5 }}
      />
      <RosSettingsFields
        domain={domain}
        middleware={middleware}
        onDomain={setDomain}
        onMiddleware={setMiddleware}
      />
      {error && (
        <div role="alert" style={{ marginTop: 8, fontSize: 11.5, color: 'var(--err)' }}>
          {error}
        </div>
      )}
      <div style={{ display: 'flex', gap: 8, marginTop: 16, justifyContent: 'flex-end' }}>
        <Button kind="ghost" size="sm" onClick={onClose}>
          Cancel
        </Button>
        <Button kind="primary" size="sm" disabled={busy} onClick={() => void submit()}>
          {busy ? <Spinner size={11} color="var(--acc-ink)" /> : 'Save'}
        </Button>
      </div>
    </ModalShell>
  )
}

function RosSettingsFields({
  domain,
  middleware,
  onDomain,
  onMiddleware
}: {
  domain: string
  middleware: RosMiddleware | ''
  onDomain: (next: string) => void
  onMiddleware: (next: RosMiddleware | '') => void
}): React.JSX.Element {
  return (
    <fieldset style={{ border: 'none', padding: 0, margin: '16px 0 0' }}>
      <legend style={{ padding: 0, fontSize: 12.5, fontWeight: 600 }}>ROS 2</legend>
      <div style={{ display: 'flex', gap: 8, marginTop: 8 }}>
        <label style={{ ...LABEL_STYLE, flex: 1 }}>
          Domain ID
          <input
            value={domain}
            onChange={(e) => onDomain(e.target.value)}
            inputMode="numeric"
            placeholder="ROS default"
            style={ROS_INPUT_STYLE}
          />
        </label>
        <label style={{ ...LABEL_STYLE, flex: 2 }}>
          Middleware
          <select
            value={middleware}
            onChange={(e) => onMiddleware(e.target.value as RosMiddleware | '')}
            style={ROS_INPUT_STYLE}
          >
            <option value="">ROS default</option>
            {Object.entries(ROS_MIDDLEWARES).map(([value, label]) => (
              <option key={value} value={value}>
                {label} ({value})
              </option>
            ))}
          </select>
        </label>
      </div>
    </fieldset>
  )
}
