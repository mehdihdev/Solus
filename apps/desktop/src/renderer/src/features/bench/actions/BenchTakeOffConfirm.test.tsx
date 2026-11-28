// SOLUSDEV-330 P2-23: the take-off confirm (live-bench.md §9): taking a recorded connection
// off the bench is asked about first. Escape is `Keep it`.
import { fireEvent, render, screen } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import { BenchTakeOffConfirm } from './BenchTakeOffConfirm'

const BODY = 'elbow is being recorded. Taking it off stops its connection.'
const LAST = 'The recording stops too.'

describe('BenchTakeOffConfirm', () => {
  it('is one dialog with the copy and the two buttons', () => {
    render(<BenchTakeOffConfirm name="elbow" last={false} onConfirm={vi.fn()} onKeep={vi.fn()} />)

    expect(screen.getAllByRole('dialog')).toHaveLength(1)
    const dialog = screen.getByRole('dialog', { name: BODY })
    expect(dialog).toHaveAttribute('aria-modal', 'true')
    expect(dialog).toHaveTextContent(BODY)
    expect(dialog).not.toHaveTextContent(LAST)
    expect(screen.getAllByRole('button').map((button) => button.textContent)).toEqual([
      'Keep it',
      'Take it off'
    ])
  })

  it("adds the recording line when it is the recording's last connection", () => {
    render(<BenchTakeOffConfirm name="elbow" last onConfirm={vi.fn()} onKeep={vi.fn()} />)

    const dialog = screen.getByRole('dialog', { name: BODY })
    expect(dialog).toHaveTextContent(`${BODY} ${LAST}`)
    expect(dialog).toHaveAccessibleDescription(LAST)
  })

  // Ruling D4.5 (R15): a recorded camera's video stops; its session goes on.
  it("reads the camera's video line, with the same two buttons, for a recorded camera", () => {
    const VIDEO =
      'head cam is being recorded. Taking it off the bench stops its video in this recording.'
    render(
      <BenchTakeOffConfirm
        name="head cam"
        last={false}
        video
        onConfirm={vi.fn()}
        onKeep={vi.fn()}
      />
    )

    const dialog = screen.getByRole('dialog', { name: VIDEO })
    expect(dialog).toHaveTextContent(VIDEO)
    expect(dialog).not.toHaveTextContent('stops its connection')
    expect(screen.getAllByRole('button').map((button) => button.textContent)).toEqual([
      'Keep it',
      'Take it off'
    ])
  })

  it('renders the name as text', () => {
    render(
      <BenchTakeOffConfirm name="<b>x</b>" last={false} onConfirm={vi.fn()} onKeep={vi.fn()} />
    )

    expect(screen.getByRole('dialog')).toHaveTextContent('<b>x</b> is being recorded.')
    expect(document.querySelector('b')).toBeNull()
  })
})

describe('BenchTakeOffConfirm answers', () => {
  it('takes it off with Take it off', () => {
    const onConfirm = vi.fn()
    const onKeep = vi.fn()
    render(<BenchTakeOffConfirm name="elbow" last onConfirm={onConfirm} onKeep={onKeep} />)
    fireEvent.click(screen.getByRole('button', { name: 'Take it off' }))

    expect(onConfirm).toHaveBeenCalledTimes(1)
    expect(onKeep).not.toHaveBeenCalled()
  })

  it('keeps it with Keep it, which holds the focus, and with Escape', () => {
    const onConfirm = vi.fn()
    const onKeep = vi.fn()
    render(<BenchTakeOffConfirm name="elbow" last onConfirm={onConfirm} onKeep={onKeep} />)

    expect(screen.getByRole('button', { name: 'Keep it' })).toHaveFocus()
    fireEvent.click(screen.getByRole('button', { name: 'Keep it' }))
    fireEvent.keyDown(screen.getByRole('dialog'), { key: 'Escape' })
    expect(onKeep).toHaveBeenCalledTimes(2)
    expect(onConfirm).not.toHaveBeenCalled()
  })

  it('keeps it once on an Escape pressed inside the dialog', () => {
    const onKeep = vi.fn()
    render(<BenchTakeOffConfirm name="elbow" last onConfirm={vi.fn()} onKeep={onKeep} />)
    fireEvent.keyDown(screen.getByRole('button', { name: 'Keep it' }), { key: 'Escape' })

    expect(onKeep).toHaveBeenCalledTimes(1)
  })

  it('still keeps it on Escape once the focus has left the dialog', () => {
    const onKeep = vi.fn()
    render(<BenchTakeOffConfirm name="elbow" last onConfirm={vi.fn()} onKeep={onKeep} />)
    ;(document.activeElement as HTMLElement).blur()
    fireEvent.keyDown(document.body, { key: 'Escape' })

    expect(onKeep).toHaveBeenCalledTimes(1)
  })

  it('does nothing on another key', () => {
    const onKeep = vi.fn()
    render(<BenchTakeOffConfirm name="elbow" last onConfirm={vi.fn()} onKeep={onKeep} />)
    fireEvent.keyDown(screen.getByRole('dialog'), { key: 'Enter' })
    fireEvent.keyDown(document.body, { key: 'a' })

    expect(onKeep).not.toHaveBeenCalled()
  })
})
