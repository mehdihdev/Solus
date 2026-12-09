// SOLUSDEV-331 — Settings › FreeCAD add-on (docs/wireflows/settings.md).
// States: detecting · FreeCAD not found · not installed (Set up → consent) ·
// installing · restart needed (Recheck) · ready (Uninstall) · needs repair
// (Reinstall). Copy follows the SOL mode (ADR-016); errors never show a path.
import { useState } from 'react'
import { Button } from '../../../components/ui/Button'
import { useSettingsStore, type SolMode } from '../../../store/settingsStore'
import { ProviderMark } from '../../workspace/ConnectedAccountsCard'
import { InlineError, Section, StatusTag, type Tone } from '../settingsUi'
import type { FreecadAddon } from './useFreecadAddon'
import { addonRowState, type AddonRowState } from './freecadAddonView'
import {
  CONSENT_CONFIRM_LABEL,
  CONSENT_COPY,
  LEARN_MORE,
  SECTION_TITLE,
  SET_UP_LABEL,
  STATE_COPY,
  UNAVAILABLE,
  errorMessage
} from './freecadAddonCopy'

const NOTE: React.CSSProperties = { fontSize: 11.5, color: 'var(--mut)', lineHeight: 1.5 }
const BUTTONS: React.CSSProperties = { display: 'flex', gap: 8, flexWrap: 'wrap' }

const TAGS: Readonly<Record<AddonRowState, { tone: Tone; label: string }>> = {
  no_freecad: { tone: 'mut', label: 'NO FREECAD' },
  not_installed: { tone: 'mut', label: 'NOT INSTALLED' },
  restart: { tone: 'warn', label: 'RESTART' },
  ready: { tone: 'ok', label: 'READY' },
  outdated: { tone: 'warn', label: 'NEEDS REPAIR' },
  tampered: { tone: 'warn', label: 'NEEDS REPAIR' }
}

function LearnMore({ mode }: { mode: SolMode }): React.JSX.Element | null {
  const [open, setOpen] = useState(false)
  if (mode !== 'Guide') return null
  return (
    <div style={NOTE}>
      <Button kind="bare" size="sm" onClick={() => setOpen((o) => !o)}>
        Learn more
      </Button>
      {open && <div style={{ marginTop: 6 }}>{LEARN_MORE}</div>}
    </div>
  )
}

function Consent({ addon, mode }: { addon: FreecadAddon; mode: SolMode }): React.JSX.Element {
  return (
    <div role="group" aria-label="Install the FreeCAD add-on" style={{ display: 'grid', gap: 8 }}>
      <div style={NOTE} data-testid="freecad-consent">
        {CONSENT_COPY[mode]}
      </div>
      <div style={BUTTONS}>
        <Button kind="primary" size="sm" onClick={addon.actions.confirmInstall}>
          {CONSENT_CONFIRM_LABEL}
        </Button>
        <Button kind="ghost" size="sm" onClick={addon.actions.cancelConsent}>
          Cancel
        </Button>
      </div>
    </div>
  )
}

function RowActions({
  addon,
  state
}: {
  addon: FreecadAddon
  state: AddonRowState
}): React.JSX.Element | null {
  const { actions } = addon
  if (state === 'not_installed') {
    return (
      <Button kind="primary" size="sm" onClick={actions.openConsent}>
        {SET_UP_LABEL}
      </Button>
    )
  }
  if (state === 'restart') {
    return (
      <>
        <Button kind="primary" size="sm" onClick={actions.recheck}>
          Recheck
        </Button>
        <Button kind="ghost" size="sm" onClick={actions.uninstall}>
          Uninstall
        </Button>
      </>
    )
  }
  if (state === 'ready') {
    return (
      <>
        <Button kind="ghost" size="sm" onClick={actions.uninstall}>
          Uninstall
        </Button>
        <Button kind="ghost" size="sm" onClick={actions.openConsent}>
          Reinstall
        </Button>
      </>
    )
  }
  if (state === 'outdated' || state === 'tampered') {
    return (
      <>
        <Button kind="primary" size="sm" onClick={actions.openConsent}>
          Reinstall
        </Button>
        <Button kind="ghost" size="sm" onClick={actions.uninstall}>
          Uninstall
        </Button>
      </>
    )
  }
  return null
}

function Controls({
  addon,
  mode,
  state
}: {
  addon: FreecadAddon
  mode: SolMode
  state: ReturnType<typeof addonRowState>
}): React.JSX.Element {
  if (addon.consentOpen) return <Consent addon={addon} mode={mode} />
  return (
    <div style={BUTTONS}>
      <RowActions addon={addon} state={state} />
    </div>
  )
}

function Body({ addon, mode }: { addon: FreecadAddon; mode: SolMode }): React.JSX.Element {
  const { snapshot, busy } = addon
  if (!snapshot) return <div />
  const state = addonRowState(snapshot)
  const copyKey = busy === 'install' ? 'installing' : busy === 'uninstall' ? 'removing' : state
  const version = snapshot.freecad.found ? snapshot.freecad.version : null
  return (
    <div style={{ display: 'grid', gap: 10 }}>
      <div style={{ display: 'flex', alignItems: 'center', gap: 12 }}>
        <ProviderMark entry={{ id: 'freecad', mark: 'FC' }} />
        <div style={{ flex: 1, minWidth: 0 }}>
          <div style={{ fontSize: 12.5, fontWeight: 500 }}>
            FreeCAD{version ? ` ${version}` : ''}
          </div>
          <div style={NOTE} data-testid="freecad-status">
            {STATE_COPY[copyKey][mode]}
          </div>
        </div>
        <StatusTag tone={TAGS[state].tone}>{TAGS[state].label}</StatusTag>
      </div>
      {!busy && <Controls addon={addon} mode={mode} state={state} />}
      {state !== 'no_freecad' && <LearnMore mode={mode} />}
      <InlineError message={addon.errorCode ? errorMessage(addon.errorCode) : null} />
    </div>
  )
}

export function FreecadAddonSection({ addon }: { addon: FreecadAddon }): React.JSX.Element {
  const mode = useSettingsStore((s) => s.solMode)
  return (
    <Section id="freecad" title={SECTION_TITLE}>
      {addon.phase === 'detecting' && (
        <div data-testid="freecad-detecting" aria-busy="true" style={NOTE}>
          {STATE_COPY.detecting[mode]}
        </div>
      )}
      {addon.phase === 'error' && (
        <div style={{ display: 'grid', gap: 8 }}>
          <InlineError message={UNAVAILABLE[mode]} />
          <div style={BUTTONS}>
            <Button kind="ghost" size="sm" onClick={addon.actions.recheck}>
              Check again
            </Button>
          </div>
        </div>
      )}
      {addon.phase === 'ready' && <Body addon={addon} mode={mode} />}
    </Section>
  )
}
