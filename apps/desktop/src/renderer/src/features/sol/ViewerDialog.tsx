// The dialog every opened artifact shares (SOLUSDEV-330, SOLUSDEV-341): title, hint, the viewer's
// own buttons, Close, and a dark stage. Escape, Close or a click outside closes it. Titles render
// as text only (model and tool output are untrusted).
import { useEffect, useRef } from 'react'
import { createPortal } from 'react-dom'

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
  useEffect(() => close.current?.focus(), [])
  return createPortal(
    <div
      className="sol-viewer-backdrop"
      onMouseDown={(event) => event.target === event.currentTarget && onClose()}
    >
      <div
        role="dialog"
        aria-modal="true"
        aria-label={title}
        className="sol-viewer popover-in"
        onKeyDown={(event) => {
          if (event.key === 'Escape') {
            event.stopPropagation()
            onClose()
          }
        }}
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
