// The Code environment dialog's sections (SOLUSDEV-250 / I3), one component
// each so every one stays small: what the live probe found (interpreter, venv),
// what the graph holds (requirements, conflicts) and what SOL proposes. Every
// unknown is named — "not found", "not probed yet" — never guessed.
import { useEffect, useRef, useState } from 'react'
import { Button } from '../../components/ui/Button'
import { Mono } from '../../components/ui/Mono'
import type { Source } from '../../lib/api/resources'
import {
  checkCodeEnvironmentVersions,
  type CheckerWarning,
  type CodeEnvironmentView,
  type CodeProbe,
  type CodeRequirements,
  type EnvironmentProposal,
  type Interpreter,
  type ProposedEnvironment,
  type ProposedRequirement,
  type VenvProbe
} from '../../lib/api/resources.codeenv'
import {
  CHECK_VERSIONS_LABEL,
  CHECK_VERSIONS_PENDING_LABEL,
  NOT_FOUND_NOTE,
  NOT_PROBED_NOTE,
  NO_PYTHON_NOTE,
  NO_REQUIREMENTS_TEXT,
  NO_VENV_NOTE,
  SECTION_STAGGER_MS,
  VERSION_NOT_CHECKED_NOTE,
  checkVersionsErrorText,
  evidencePins,
  hasUncheckedVersion,
  plural,
  versionSourceHint
} from '../project/codeEnvironment.constants'

const LINE: React.CSSProperties = { fontSize: 12, lineHeight: 1.5 }
const MUTED: React.CSSProperties = { ...LINE, color: 'var(--mut)' }
const MONO: React.CSSProperties = { fontFamily: 'var(--font-mono)', fontSize: 11 }

/** A titled region; `index` staggers its entrance after the one before. */
export function Section({
  title,
  index,
  children
}: {
  title: string
  index: number
  children: React.ReactNode
}): React.JSX.Element {
  return (
    <section
      aria-label={title}
      className="code-env-in"
      style={{ marginTop: 16, animationDelay: `${index * SECTION_STAGGER_MS}ms` }}
    >
      <Mono size={9.5} style={{ display: 'block', marginBottom: 6 }}>
        {title}
      </Mono>
      {children}
    </section>
  )
}

/** A monospace chip for a path, a file or a requirement. */
export function Chip({ children }: { children: string }): React.JSX.Element {
  return (
    <span
      style={{
        ...MONO,
        display: 'inline-block',
        padding: '2px 7px',
        borderRadius: 4,
        background: 'var(--sur2)',
        border: '1px solid var(--bd)',
        margin: '0 6px 6px 0',
        maxWidth: '100%',
        overflow: 'hidden',
        textOverflow: 'ellipsis',
        whiteSpace: 'nowrap',
        verticalAlign: 'top'
      }}
    >
      {children}
    </span>
  )
}

function ChipList({ items }: { items: readonly string[] }): React.JSX.Element {
  return (
    <div style={{ display: 'flex', flexWrap: 'wrap' }}>
      {items.map((item) => (
        <Chip key={item}>{item}</Chip>
      ))}
    </div>
  )
}

/** How the version is known; nothing when it is not known at all. */
function sourceHint({ version, version_source }: Interpreter): string | null {
  return version === null ? null : versionSourceHint(version_source)
}

function InterpreterRow(program: Interpreter): React.JSX.Element {
  const hint = sourceHint(program)
  return (
    <div style={{ display: 'flex', gap: 10, alignItems: 'baseline', ...LINE }}>
      <span style={{ fontWeight: 600, minWidth: 56 }}>
        {program.version ?? VERSION_NOT_CHECKED_NOTE}
      </span>
      {hint && <span style={{ color: 'var(--mut)', fontSize: 11 }}>{hint}</span>}
      <span style={{ ...MONO, color: 'var(--mut)' }}>{program.path}</span>
    </div>
  )
}

function uvPresence(uv: Interpreter | null): string {
  if (!uv) return `uv ${NOT_FOUND_NOTE}`
  const hint = sourceHint(uv)
  return `uv ${uv.version ?? VERSION_NOT_CHECKED_NOTE}${hint ? ` · ${hint}` : ''}`
}

function toolPresence(probe: CodeProbe): string[] {
  const conda = probe.conda
    ? `conda · ${plural(probe.conda.envs.length, 'env')}`
    : `conda ${NOT_FOUND_NOTE}`
  return [uvPresence(probe.uv), conda]
}

export type CheckVersions = (projectId: string, machineId: string) => Promise<CodeEnvironmentView>

interface VersionCheck {
  /** The probe to show: the check's answer until the view brings a newer probe.
   *  Null when the view has none and no check is running or answered. */
  probe: CodeProbe | null
  pending: boolean
  error: string | null
  /** Null when there is nothing to check, or no folder of this machine to ask. */
  run: (() => void) | null
}

/** The last probe the view brought. §2.1: a GET landing mid-check may answer
 *  `probe: null`; the rows the person pressed the button on stay up meanwhile. */
function useLastProbe(probe: CodeProbe | null): CodeProbe | null {
  const [held, setHeld] = useState(probe)
  if (probe && probe !== held) setHeld(probe)
  return probe ?? held
}

/** The person's own Check versions press (docs/api/code-environment.md §2.1).
 *  Nothing here is reachable by SOL: it runs only from the button's click. */
function useVersionCheck(
  probe: CodeProbe | null,
  source: Source | null,
  check: CheckVersions
): VersionCheck {
  const [answer, setAnswer] = useState<{ for: CodeProbe | null; probe: CodeProbe } | null>(null)
  const [pending, setPending] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const held = useLastProbe(probe)
  // The view re-fetches (poll, window focus) while a check is in flight, so the
  // answer is keyed to the probe current when it arrives (null included), not
  // the clicked one.
  const latest = useRef(probe)
  useEffect(() => {
    latest.current = probe
  })
  // Without a probe from the view, the held rows show only while the check runs.
  const current = pending ? held : probe
  const shown = answer?.for === probe ? answer.probe : current
  const machineId = source?.config.machine_id
  const canAsk =
    source !== null && typeof machineId === 'string' && shown !== null && hasUncheckedVersion(shown)
  const run = (): void => {
    if (pending || !canAsk) return
    setPending(true)
    setError(null)
    check(source.project_id, machineId)
      .then((view) => view.probe && setAnswer({ for: latest.current, probe: view.probe }))
      .catch((failure: unknown) => setError(checkVersionsErrorText(failure)))
      .finally(() => setPending(false))
  }
  return { probe: shown, pending, error, run: canAsk ? run : null }
}

function CheckVersionsControl({ check }: { check: VersionCheck }): React.JSX.Element | null {
  if (!check.run && !check.error) return null
  return (
    <div style={{ marginTop: 8 }}>
      {check.run && (
        <Button kind="soft" size="sm" disabled={check.pending} onClick={check.run}>
          {check.pending ? CHECK_VERSIONS_PENDING_LABEL : CHECK_VERSIONS_LABEL}
        </Button>
      )}
      {check.error && (
        <div role="alert" style={{ marginTop: 6, fontSize: 11.5, color: 'var(--err)' }}>
          {check.error}
        </div>
      )}
    </div>
  )
}

interface InterpreterSectionProps {
  probe: CodeProbe | null
  /** This machine's `local` source: the Check versions button asks for it. */
  source?: Source | null
  check?: CheckVersions
}

function InterpreterRows({
  probe,
  versions
}: {
  probe: CodeProbe
  versions: VersionCheck
}): React.JSX.Element {
  // The default python leads; the other interpreters follow without repeating it.
  const others = probe.interpreters.filter((i) => i.path !== probe.python?.path)
  return (
    <div>
      {probe.python ? (
        <InterpreterRow {...probe.python} />
      ) : (
        <div style={MUTED}>{NO_PYTHON_NOTE}</div>
      )}
      {others.map((i) => (
        <InterpreterRow key={i.path} {...i} />
      ))}
      <div style={{ ...MUTED, marginTop: 4, display: 'flex', gap: 14 }}>
        {toolPresence(probe).map((text) => (
          <span key={text}>{text}</span>
        ))}
      </div>
      <CheckVersionsControl check={versions} />
    </div>
  )
}

export function InterpreterSection({
  probe,
  source = null,
  check = checkCodeEnvironmentVersions
}: InterpreterSectionProps): React.JSX.Element {
  // Held here, above the null-probe branch, so a check outlives a probe-less view.
  const versions = useVersionCheck(probe, source, check)
  if (versions.probe) return <InterpreterRows probe={versions.probe} versions={versions} />
  return (
    <div>
      <div style={MUTED}>{NOT_PROBED_NOTE}</div>
      <CheckVersionsControl check={versions} />
    </div>
  )
}

function packagesLine(venv: VenvProbe): string {
  const count = venv.packages.length
  return venv.truncated ? `${plural(count, 'package')} listed, and more` : plural(count, 'package')
}

export function VenvSection({ probe }: { probe: CodeProbe | null }): React.JSX.Element {
  if (!probe) return <div style={MUTED}>{NOT_PROBED_NOTE}</div>
  const venv = probe.venv
  if (!venv) return <div style={MUTED}>{NO_VENV_NOTE}</div>
  return (
    <div>
      <div style={{ display: 'flex', gap: 10, alignItems: 'baseline', ...LINE }}>
        <span style={MONO}>{venv.path}</span>
        <span style={{ color: 'var(--mut)' }}>Python {venv.python_version}</span>
      </div>
      <div style={{ ...MUTED, margin: '4px 0 6px' }}>{packagesLine(venv)}</div>
      <ChipList items={venv.packages.map((p) => `${p.name} ${p.version}`)} />
    </div>
  )
}

export function RequirementsSection({
  requirements
}: {
  requirements: CodeRequirements
}): React.JSX.Element {
  return (
    <div>
      <div style={{ ...MUTED, marginBottom: 6 }}>{plural(requirements.count, 'requirement')}</div>
      <ChipList items={requirements.files} />
    </div>
  )
}

function ConflictCard({ warning }: { warning: CheckerWarning }): React.JSX.Element {
  return (
    <div style={{ marginBottom: 10 }}>
      <div style={{ ...LINE, color: 'var(--err)' }}>{warning.message}</div>
      {evidencePins(warning.evidence).map((pin) => (
        <div key={`${pin.source_file}:${pin.specifier}`} style={{ ...MONO, color: 'var(--mut)' }}>
          {pin.specifier} · {pin.source_file}
        </div>
      ))}
    </div>
  )
}

export function ConflictsSection({
  conflicts
}: {
  conflicts: readonly CheckerWarning[]
}): React.JSX.Element {
  if (conflicts.length === 0) return <div style={MUTED}>No conflicts found.</div>
  return (
    <div>
      {conflicts.map((warning, i) => (
        <ConflictCard key={`${warning.checker_id}-${i}`} warning={warning} />
      ))}
    </div>
  )
}

function requirementChip(req: ProposedRequirement): string {
  return `${req.name}${req.specifier}`
}

function EnvironmentCard({ environment }: { environment: ProposedEnvironment }): React.JSX.Element {
  return (
    <div
      data-testid={`proposal-${environment.name}`}
      style={{
        border: '1px solid var(--bd)',
        borderRadius: 6,
        padding: '10px 12px',
        marginBottom: 8,
        background: 'var(--sur)'
      }}
    >
      <div style={{ ...LINE, fontWeight: 600, marginBottom: 4 }}>{environment.name}</div>
      <ChipList items={environment.source_files} />
      <div style={{ ...MUTED, margin: '2px 0 6px' }}>
        {plural(environment.requirements.length, 'requirement')}
      </div>
      <ChipList items={environment.requirements.map(requirementChip)} />
    </div>
  )
}

function proposalHeadline(proposal: EnvironmentProposal): string {
  return proposal.split
    ? `Split into ${plural(proposal.environments.length, 'environment')}`
    : 'Single environment'
}

export function ProposalSection({
  proposal,
  requirementCount
}: {
  proposal: EnvironmentProposal | null
  requirementCount: number
}): React.JSX.Element {
  if (requirementCount === 0 || !proposal) return <div style={MUTED}>{NO_REQUIREMENTS_TEXT}</div>
  return (
    <div>
      <div style={{ ...MUTED, marginBottom: 8 }}>{proposalHeadline(proposal)}</div>
      {proposal.environments.map((environment) => (
        <EnvironmentCard key={environment.name} environment={environment} />
      ))}
    </div>
  )
}
