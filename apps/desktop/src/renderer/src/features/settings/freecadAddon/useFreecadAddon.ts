// SOLUSDEV-331 — Settings › FreeCAD add-on state, over window.solus.freecadAddon
// (docs/wireflows/settings.md). Every call goes through the typed bridge; null
// outside Electron. Install/uninstall always send the user's consent.
import { useCallback, useEffect, useRef, useState } from 'react'
import type {
  AddonErrorCode,
  AddonResult,
  FreecadAddonBridge
} from '../../../../../main/freecadAddon/channels'
import { applyResult, type AddonSnapshot } from './freecadAddonView'

export type AddonPhase = 'detecting' | 'ready' | 'error'
export type AddonBusy = 'install' | 'uninstall' | null

export interface FreecadAddonActions {
  /** `Set up` / `Reinstall`: opens the consent step. */
  openConsent: () => void
  cancelConsent: () => void
  /** The consent step's confirm button: the user-consented install. */
  confirmInstall: () => void
  uninstall: () => void
  /** `Recheck` / `Check again`. */
  recheck: () => void
}

export interface FreecadAddon {
  available: boolean
  phase: AddonPhase
  snapshot: AddonSnapshot | null
  busy: AddonBusy
  consentOpen: boolean
  errorCode: AddonErrorCode | null
  actions: FreecadAddonActions
}

export function getFreecadAddonBridge(): FreecadAddonBridge | null {
  const solus = (window as unknown as { solus?: { freecadAddon?: FreecadAddonBridge } }).solus
  return solus?.freecadAddon ?? null
}

const settled = (call: () => Promise<AddonResult>): Promise<AddonResult> =>
  call().catch((): AddonResult => ({ ok: false, code: 'internal' }))

export function useFreecadAddon(bridge: FreecadAddonBridge | null): FreecadAddon {
  const [phase, setPhase] = useState<AddonPhase>('detecting')
  const [snapshot, setSnapshot] = useState<AddonSnapshot | null>(null)
  const [busy, setBusy] = useState<AddonBusy>(null)
  const [consentOpen, setConsentOpen] = useState(false)
  const [errorCode, setErrorCode] = useState<AddonErrorCode | null>(null)
  const snapshotRef = useRef<AddonSnapshot | null>(null)
  const busyRef = useRef<AddonBusy>(null)

  const take = useCallback((result: AddonResult): boolean => {
    const next = applyResult(snapshotRef.current, result)
    if (next === null) {
      setErrorCode(result.ok ? 'internal' : result.code)
      return false
    }
    snapshotRef.current = next
    setSnapshot(next)
    setErrorCode(null)
    return true
  }, [])

  const recheck = useCallback(() => {
    if (!bridge) return
    void settled(() => bridge.status()).then((result) => {
      if (take(result)) return setPhase('ready')
      setPhase(snapshotRef.current ? 'ready' : 'error')
    })
  }, [bridge, take])

  useEffect(recheck, [recheck])

  const run = useCallback(
    (kind: 'install' | 'uninstall') => {
      if (!bridge || busyRef.current !== null) return
      busyRef.current = kind
      setBusy(kind)
      setConsentOpen(false)
      setErrorCode(null)
      void settled(() => bridge[kind]({ consent: true })).then((result) => {
        take(result)
        busyRef.current = null
        setBusy(null)
      })
    },
    [bridge, take]
  )

  return {
    available: bridge !== null,
    phase,
    snapshot,
    busy,
    consentOpen,
    errorCode,
    actions: {
      openConsent: () => setConsentOpen(true),
      cancelConsent: () => setConsentOpen(false),
      confirmInstall: () => run('install'),
      uninstall: () => run('uninstall'),
      recheck
    }
  }
}
