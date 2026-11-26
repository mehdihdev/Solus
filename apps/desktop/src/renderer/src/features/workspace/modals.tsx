// Shared workspace modals (extracted from HomeScreen so Home and Team reuse one
// implementation — DRY). ModalShell provides the dim backdrop + centered card;
// NameModal is the generic single-field create/rename dialog; JoinTeamModal
// redeems an invite token; DeleteConfirmModal is the destructive confirm.
import { useEffect, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { Button } from '../../components/ui/Button'
import { Card } from '../../components/ui/Card'
import { Spinner } from '../../components/ui/Spinner'
import { PlanLimitNotice } from './PlanLimitNotice'

/** A refusal the modal shows in place of its generic error (SOLUSDEV-244 /
 *  HOME H5). `upgrade` marks a plan limit: the Upgrade button appears beside
 *  the sentence when the modal was given an `onUpgrade`. */
export interface ModalFailure {
  message: string
  upgrade?: boolean
}

/** A modal callback's verdict: success, a plain failure, or a named refusal. */
export type ModalResult = boolean | ModalFailure

function FailureLine({
  failure,
  onUpgrade
}: {
  failure: ModalFailure
  onUpgrade?: () => void
}): React.JSX.Element {
  if (failure.upgrade) return <PlanLimitNotice message={failure.message} onUpgrade={onUpgrade} />
  return <div style={{ marginTop: 8, fontSize: 11.5, color: 'var(--err)' }}>{failure.message}</div>
}

/** Open shells that close on Escape, oldest first: only the topmost answers. */
const ESCAPE_SHELLS: symbol[] = []

/** Focus into the dialog on mount (unless a child already took it) and back to
 *  the opener on unmount. */
function useModalFocus(cardRef: React.RefObject<HTMLDivElement | null>): void {
  useEffect(() => {
    const opener = document.activeElement instanceof HTMLElement ? document.activeElement : null
    const card = cardRef.current
    if (card && !card.contains(document.activeElement)) card.focus()
    return () => {
      if (opener?.isConnected) opener.focus()
    }
  }, [cardRef])
}

/** Opt-in Escape-to-close (SOLUSDEV-216). Opt-in so existing modals that own
 *  their Escape handling keep it unchanged; only the topmost opted-in shell closes. */
function useEscapeToClose(enabled: boolean, onClose: () => void): void {
  const closeRef = useRef(onClose)
  useEffect(() => {
    closeRef.current = onClose
  }, [onClose])
  useEffect(() => {
    if (!enabled) return
    const id = Symbol('modal')
    ESCAPE_SHELLS.push(id)
    const onKeyDown = (event: KeyboardEvent): void => {
      if (event.key !== 'Escape' || ESCAPE_SHELLS[ESCAPE_SHELLS.length - 1] !== id) return
      event.preventDefault()
      closeRef.current()
    }
    document.addEventListener('keydown', onKeyDown)
    return () => {
      document.removeEventListener('keydown', onKeyDown)
      ESCAPE_SHELLS.splice(ESCAPE_SHELLS.indexOf(id), 1)
    }
  }, [enabled])
}

/** Shared modal chrome: dim backdrop, centered card, click-out to close, focus
 *  moved in and restored. `closeOnEscape` opts into Escape-to-close.
 *  `labelledBy` (an element id inside the modal) makes the card a labelled
 *  `role="dialog"`; without it the caller supplies its own dialog semantics.
 *  Entrance motion via .modal-backdrop-in/.modal-card-in (main.css). */
export function ModalShell({
  onClose,
  width = 360,
  labelledBy,
  closeOnEscape = false,
  pad = 24,
  children
}: {
  onClose: () => void
  /** Card width; the default fits the single-field dialogs. */
  width?: number
  /** Card padding; 0 lets a caller lay out its own header/body/footer edge to edge. */
  pad?: number
  labelledBy?: string
  closeOnEscape?: boolean
  children: React.ReactNode
}): React.JSX.Element {
  const cardRef = useRef<HTMLDivElement>(null)
  useModalFocus(cardRef)
  useEscapeToClose(closeOnEscape, onClose)
  const dialogProps = labelledBy
    ? { role: 'dialog', 'aria-modal': true, 'aria-labelledby': labelledBy }
    : {}
  // Portalled to <body>: a modal opened from a row inside a transformed or
  // stacking ancestor (Home's animated Sources rows) was positioned and
  // overlapped relative to that row instead of the window (SOLUSDEV-330).
  return createPortal(
    <div
      className="modal-backdrop-in"
      style={{
        position: 'fixed',
        inset: 0,
        background: 'rgba(0,0,0,0.55)',
        zIndex: 70,
        display: 'flex',
        alignItems: 'center',
        justifyContent: 'center'
      }}
      onClick={onClose}
    >
      <div
        ref={cardRef}
        tabIndex={-1}
        {...dialogProps}
        className="modal-card-in"
        style={{ outline: 'none' }}
        onClick={(e) => e.stopPropagation()}
      >
        <Card pad={pad} style={{ width, boxShadow: '0 18px 60px rgba(0,0,0,0.5)' }}>
          {children}
        </Card>
      </div>
    </div>,
    document.body
  )
}

export const MODAL_INPUT_STYLE: React.CSSProperties = {
  width: '100%',
  boxSizing: 'border-box',
  marginTop: 16,
  background: 'var(--bg)',
  color: 'var(--tx)',
  border: '1px solid var(--bd)',
  borderRadius: 3,
  padding: '10px 12px',
  fontSize: 13,
  fontFamily: 'var(--font-ui)',
  outline: 'none'
}

export function NameModal({
  title,
  label,
  submitLabel = 'Create',
  initial = '',
  errorText = 'Something went wrong. Please try again.',
  maxLength,
  onClose,
  onSubmit,
  onUpgrade
}: {
  title: string
  label: string
  submitLabel?: string
  initial?: string
  errorText?: string
  /** Client-side mirror of the server's length cap, when the field has one. */
  maxLength?: number
  onClose: () => void
  /** Resolve true on success (modal closes), false for the generic error, or a
   *  ModalFailure to keep it open with a NAMED refusal (a plan limit shows Upgrade). */
  onSubmit: (name: string) => Promise<ModalResult>
  onUpgrade?: () => void
}): React.JSX.Element {
  const [name, setName] = useState(initial)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<ModalFailure | null>(null)
  const submit = async (): Promise<void> => {
    if (!name.trim()) return
    setBusy(true)
    setError(null)
    const result = await onSubmit(name.trim())
    if (result === true) {
      onClose()
      return
    }
    setBusy(false)
    setError(result === false ? { message: errorText } : result)
  }
  return (
    <ModalShell onClose={onClose}>
      <div style={{ fontSize: 16, fontWeight: 600 }}>{title}</div>
      <input
        aria-label={label}
        value={name}
        onChange={(e) => setName(e.target.value)}
        placeholder={label}
        autoFocus
        maxLength={maxLength}
        onKeyDown={(e) => e.key === 'Enter' && void submit()}
        style={MODAL_INPUT_STYLE}
      />
      {error && <FailureLine failure={error} onUpgrade={onUpgrade} />}
      <div style={{ display: 'flex', gap: 8, marginTop: 16, justifyContent: 'flex-end' }}>
        <Button kind="ghost" size="sm" onClick={onClose}>
          Cancel
        </Button>
        <Button kind="primary" size="sm" onClick={() => void submit()}>
          {busy ? <Spinner size={11} color="var(--acc-ink)" /> : submitLabel}
        </Button>
      </div>
    </ModalShell>
  )
}

export function JoinTeamModal({
  onClose,
  onJoin,
  onUpgrade
}: {
  onClose: () => void
  /** Resolve true on success (modal closes), false for the generic error, or a
   *  ModalFailure naming why the token was refused (a plan limit shows Upgrade). */
  onJoin: (token: string) => Promise<ModalResult>
  onUpgrade?: () => void
}): React.JSX.Element {
  const [token, setToken] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<ModalFailure | null>(null)

  const submit = async (): Promise<void> => {
    if (!token.trim()) return
    setBusy(true)
    setError(null)
    const result = await onJoin(token.trim())
    setBusy(false)
    if (result === true) {
      onClose()
      return
    }
    setError(
      result === false
        ? {
            message:
              "Couldn't join with that token. It may be invalid, expired, or for another email."
          }
        : result
    )
  }

  return (
    <ModalShell onClose={onClose}>
      <div style={{ fontSize: 16, fontWeight: 600 }}>Join a team</div>
      <div style={{ fontSize: 12, color: 'var(--mut)', marginTop: 4, lineHeight: 1.5 }}>
        Paste the one-time invite token a teammate shared with you.
      </div>
      <input
        aria-label="Invite token"
        value={token}
        onChange={(e) => setToken(e.target.value)}
        placeholder="invite token"
        autoFocus
        onKeyDown={(e) => e.key === 'Enter' && void submit()}
        style={{ ...MODAL_INPUT_STYLE, fontFamily: 'var(--font-mono)' }}
      />
      {error && <FailureLine failure={error} onUpgrade={onUpgrade} />}
      <div style={{ display: 'flex', gap: 8, marginTop: 16, justifyContent: 'flex-end' }}>
        <Button kind="ghost" size="sm" onClick={onClose}>
          Cancel
        </Button>
        <Button kind="primary" size="sm" onClick={() => void submit()}>
          {busy ? <Spinner size={11} color="var(--acc-ink)" /> : 'Join'}
        </Button>
      </div>
    </ModalShell>
  )
}

export function DeleteConfirmModal({
  name,
  onClose,
  onConfirm,
  noun = 'project',
  detail = 'and its graph'
}: {
  name: string
  onClose: () => void
  /** Resolve true on success (modal closes) or false to keep it open with an error. */
  onConfirm: () => Promise<boolean>
  /** What is being deleted — drives the heading, button, and error copy. */
  noun?: string
  /** What goes with it (e.g. "and its graph", "and its messages"). */
  detail?: string
}): React.JSX.Element {
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const confirm = async (): Promise<void> => {
    setBusy(true)
    setError(null)
    const ok = await onConfirm()
    if (ok) {
      onClose()
      return
    }
    setBusy(false)
    setError(`Couldn't delete this ${noun}. Check your access and try again.`)
  }
  return (
    <ModalShell onClose={onClose}>
      <div style={{ fontSize: 16, fontWeight: 600 }}>Delete {noun}</div>
      <div style={{ fontSize: 12.5, color: 'var(--mut)', marginTop: 8, lineHeight: 1.55 }}>
        Permanently delete <strong style={{ color: 'var(--tx)' }}>{name}</strong> {detail}. This
        cannot be undone.
      </div>
      {error && <div style={{ marginTop: 8, fontSize: 11.5, color: 'var(--err)' }}>{error}</div>}
      <div style={{ display: 'flex', gap: 8, marginTop: 18, justifyContent: 'flex-end' }}>
        <Button kind="ghost" size="sm" onClick={onClose}>
          Cancel
        </Button>
        <Button kind="danger" size="sm" onClick={() => void confirm()}>
          {busy ? <Spinner size={11} /> : `Delete ${noun}`}
        </Button>
      </div>
    </ModalShell>
  )
}

/** A yes/no confirmation for an action with real effect (CLAUDE.md §7): the
 *  body names the concrete target and consequence; nothing runs until the
 *  danger button is clicked. A false or ModalFailure result keeps it open. */
export function ConfirmModal({
  title,
  body,
  confirmLabel,
  onClose,
  onConfirm
}: {
  title: string
  body: React.ReactNode
  confirmLabel: string
  onClose: () => void
  onConfirm: () => Promise<ModalResult>
}): React.JSX.Element {
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<ModalFailure | null>(null)
  const confirm = async (): Promise<void> => {
    setBusy(true)
    setError(null)
    const result = await onConfirm()
    if (result === true) {
      onClose()
      return
    }
    setBusy(false)
    setError(
      result === false ? { message: "That didn't work. Check your role and try again." } : result
    )
  }
  return (
    <ModalShell onClose={onClose}>
      <div style={{ fontSize: 16, fontWeight: 600 }}>{title}</div>
      <div style={{ fontSize: 12.5, color: 'var(--mut)', marginTop: 8, lineHeight: 1.55 }}>
        {body}
      </div>
      {error && <FailureLine failure={error} />}
      <div style={{ display: 'flex', gap: 8, marginTop: 18, justifyContent: 'flex-end' }}>
        <Button kind="ghost" size="sm" onClick={onClose}>
          Cancel
        </Button>
        <Button kind="danger" size="sm" onClick={() => void confirm()}>
          {busy ? <Spinner size={11} /> : confirmLabel}
        </Button>
      </div>
    </ModalShell>
  )
}
