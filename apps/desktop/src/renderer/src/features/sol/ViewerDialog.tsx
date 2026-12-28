// The dialog every opened artifact shares (SOLUSDEV-330, SOLUSDEV-341): title, hint, the viewer's
// own buttons, Close, and a dark stage. Escape, Close or a click outside closes it. Titles render
// as text only (model and tool output are untrusted).
import { useEffect, useRef } from 'react'
import { createPortal } from 'react-dom'

const FOCUSABLE = 'button:not(:disabled), a[href], input:not(:disabled), [tabindex="0"]'

/** Escape closes and Tab stays inside, wherever the focus is: a button that was pressed may be
 *  gone or disabled by now. The focus goes back to where it was when the dialog closes. */
function useModalKeys(dialog: React.RefObject<HTMLElement | null>, onClose: () => void): void {
  useEffect(() => {
    const before = document.activeElement
    return () => {
      if (before instanceof HTMLElement && before.isConnected) before.focus()
    }
  }, [])
  useEffect(() => {
    const onKey = (event: KeyboardEvent): void => {
      if (event.key === 'Escape') {
        event.stopPropagation()
        onClose()
      }
      if (event.key !== 'Tab' || !dialog.current) return
      const stops = [...dialog.current.querySelectorAll<HTMLElement>(FOCUSABLE)]
      const at = stops.indexOf(document.activeElement as HTMLElement)
      const leaves = at === -1 || at === (event.shiftKey ? 0 : stops.length - 1)
      if (!leaves) return
      event.preventDefault()
      stops.at(event.shiftKey ? -1 : 0)?.focus()
    }
    window.addEventListener('keydown', onKey, true)
    return () => window.removeEventListener('keydown', onKey, true)
  }, [dialog, onClose])
}

export function ViewerDialog({
  title,
  hint,
  actions,
  onClose,
  children
}: {
  title: string
  hint: React.ReactNode
  actions?: React.ReactNode
  onClose: () => void
  children: React.ReactNode
}): React.JSX.Element {
  const close = useRef<HTMLButtonElement>(null)
  const dialog = useRef<HTMLDivElement>(null)
  useModalKeys(dialog, onClose)
  useEffect(() => close.current?.focus(), [])
  return createPortal(
    <div
      className="sol-viewer-backdrop"
      onMouseDown={(event) => event.target === event.currentTarget && onClose()}
    >
      <div
        ref={dialog}
        role="dialog"
        aria-modal="true"
        aria-label={title}
        className="sol-viewer popover-in"
      >
        <header className="sol-viewer-head">
          <span className="sol-viewer-title">{title}</span>
          <span className="sol-viewer-hint">{hint}</span>
          {actions}
          <button ref={close} type="button" className="sol-region-ask" onClick={onClose}>
            Close
          </button>
        </header>
        <div className="sol-viewer-stage">{children}</div>
      </div>
    </div>,
    document.body
  )
}
