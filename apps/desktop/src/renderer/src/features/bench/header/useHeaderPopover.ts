/**
 * A header popover (the picker's list, the findings list): Escape closes it and gives the focus
 * back to its trigger; a press outside the panel and the trigger closes it.
 */
import { useCallback, useEffect, useRef, useState, type RefObject } from 'react'

export interface HeaderPopover {
  open: boolean
  trigger: RefObject<HTMLButtonElement | null>
  panel: RefObject<HTMLDivElement | null>
  show: () => void
  toggle: () => void
  /** Closes; by default the focus goes back to the trigger. */
  close: (refocus?: boolean) => void
}

/** A header popover: Escape closes it and gives the focus back; a press outside closes it. */
export function useHeaderPopover(): HeaderPopover {
  const [open, setOpen] = useState(false)
  const trigger = useRef<HTMLButtonElement>(null)
  const panel = useRef<HTMLDivElement>(null)
  const close = useCallback((refocus = true): void => {
    setOpen(false)
    if (refocus) trigger.current?.focus()
  }, [])
  useEffect(() => {
    if (!open) return
    const onKey = (event: KeyboardEvent): void => {
      if (event.key === 'Escape') close()
    }
    const onDown = (event: MouseEvent): void => {
      const target = event.target as Node | null
      if (target === null || panel.current?.contains(target)) return
      if (trigger.current?.contains(target)) return
      close(false)
    }
    document.addEventListener('keydown', onKey)
    document.addEventListener('mousedown', onDown)
    return () => {
      document.removeEventListener('keydown', onKey)
      document.removeEventListener('mousedown', onDown)
    }
  }, [open, close])
  const show = useCallback(() => setOpen(true), [])
  const toggle = useCallback(() => setOpen((was) => !was), [])
  return { open, trigger, panel, show, toggle, close }
}
