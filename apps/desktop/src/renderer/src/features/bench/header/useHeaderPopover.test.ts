// SOLUSDEV-330 lint lane L2: the header popover's hook, moved out of `BenchPicker.tsx` so the
// component file exports components only. Escape closes and gives the focus back; a press
// outside closes without moving it; a press on the panel or the trigger keeps it open.
import { act, renderHook } from '@testing-library/react'
import { afterEach, describe, expect, it } from 'vitest'
import { useHeaderPopover } from './useHeaderPopover'

const uhpMount = (): { current: ReturnType<typeof useHeaderPopover> } => {
  const { result } = renderHook(() => useHeaderPopover())
  return result
}

const uhpPress = (target: EventTarget): void => {
  act(() => {
    target.dispatchEvent(new MouseEvent('mousedown', { bubbles: true }))
  })
}

afterEach(() => {
  document.body.replaceChildren()
})

describe('useHeaderPopover', () => {
  it('starts closed; show opens it and toggle flips it', () => {
    const popover = uhpMount()
    expect(popover.current.open).toBe(false)
    act(() => popover.current.show())
    expect(popover.current.open).toBe(true)
    act(() => popover.current.toggle())
    expect(popover.current.open).toBe(false)
  })

  it('closes on Escape and gives the focus back to the trigger', () => {
    const popover = uhpMount()
    const trigger = document.createElement('button')
    document.body.append(trigger)
    popover.current.trigger.current = trigger
    act(() => popover.current.show())
    act(() => {
      document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape' }))
    })
    expect(popover.current.open).toBe(false)
    expect(document.activeElement).toBe(trigger)
  })

  it('closes on a press outside without moving the focus there', () => {
    const popover = uhpMount()
    const trigger = document.createElement('button')
    const outside = document.createElement('p')
    document.body.append(trigger, outside)
    popover.current.trigger.current = trigger
    act(() => popover.current.show())
    uhpPress(outside)
    expect(popover.current.open).toBe(false)
    expect(document.activeElement).not.toBe(trigger)
  })

  it('stays open on a press inside the panel or on the trigger', () => {
    const popover = uhpMount()
    const trigger = document.createElement('button')
    const panel = document.createElement('div')
    document.body.append(trigger, panel)
    popover.current.trigger.current = trigger
    popover.current.panel.current = panel
    act(() => popover.current.show())
    uhpPress(panel)
    uhpPress(trigger)
    expect(popover.current.open).toBe(true)
  })

  it('close(false) closes without giving the focus back', () => {
    const popover = uhpMount()
    const trigger = document.createElement('button')
    document.body.append(trigger)
    popover.current.trigger.current = trigger
    act(() => popover.current.show())
    act(() => popover.current.close(false))
    expect(popover.current.open).toBe(false)
    expect(document.activeElement).not.toBe(trigger)
  })
})
