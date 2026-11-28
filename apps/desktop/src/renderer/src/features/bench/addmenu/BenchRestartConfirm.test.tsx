// SOLUSDEV-330 P2-16: the restart confirm (live-bench.md §8).
import { fireEvent, render, screen } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import { BenchRestartConfirm } from './BenchRestartConfirm'

const headlines = new Map([['usb_serial:A', 'USB adapter']])

describe('BenchRestartConfirm', () => {
  it('is one dialog with the title, the body and the two buttons', () => {
    render(
      <BenchRestartConfirm
        boards={['usb_serial:A']}
        headlines={headlines}
        onConfirm={vi.fn()}
        onCancel={vi.fn()}
      />
    )
    expect(screen.getAllByRole('dialog')).toHaveLength(1)
    const dialog = screen.getByRole('dialog', { name: 'Restart the board to listen?' })
    expect(dialog).toHaveTextContent(
      'Listening to USB adapter restarts it. Whatever it is running starts again from the beginning.'
    )
    expect(screen.getByRole('button', { name: 'Restart and listen' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Not now' })).toBeInTheDocument()
  })

  it('names every board, the headline else the ref in mono', () => {
    render(
      <BenchRestartConfirm
        boards={['usb_serial:A', 'usb_serial:B']}
        headlines={headlines}
        onConfirm={vi.fn()}
        onCancel={vi.fn()}
      />
    )
    const dialog = screen.getByRole('dialog')
    expect(dialog).toHaveTextContent(
      'Listening to USB adapter and usb_serial:B restarts them. Whatever they are running starts again from the beginning.'
    )
    const ref = screen.getByText('usb_serial:B')
    expect(ref.tagName).toBe('CODE')
    expect(screen.getByText('USB adapter').tagName).not.toBe('CODE')
  })

  it('renders a board name as text', () => {
    render(
      <BenchRestartConfirm
        boards={['<b>x</b>']}
        headlines={new Map()}
        onConfirm={vi.fn()}
        onCancel={vi.fn()}
      />
    )
    expect(screen.getByText('<b>x</b>')).toBeInTheDocument()
    expect(document.querySelector('b')).toBeNull()
  })
})

describe('BenchRestartConfirm answers', () => {
  it('confirms with Restart and listen', () => {
    const onConfirm = vi.fn()
    const onCancel = vi.fn()
    render(
      <BenchRestartConfirm
        boards={['usb_serial:A']}
        headlines={headlines}
        onConfirm={onConfirm}
        onCancel={onCancel}
      />
    )
    fireEvent.click(screen.getByRole('button', { name: 'Restart and listen' }))
    expect(onConfirm).toHaveBeenCalledTimes(1)
    expect(onCancel).not.toHaveBeenCalled()
  })

  it('cancels with Not now and with Escape', () => {
    const onCancel = vi.fn()
    render(
      <BenchRestartConfirm
        boards={['usb_serial:A']}
        headlines={headlines}
        onConfirm={vi.fn()}
        onCancel={onCancel}
      />
    )
    expect(screen.getByRole('button', { name: 'Not now' })).toHaveFocus()
    fireEvent.click(screen.getByRole('button', { name: 'Not now' }))
    fireEvent.keyDown(screen.getByRole('dialog'), { key: 'Escape' })
    expect(onCancel).toHaveBeenCalledTimes(2)
  })

  it('still cancels on Escape once the focus has left the dialog', () => {
    const onCancel = vi.fn()
    render(
      <BenchRestartConfirm
        boards={['usb_serial:A']}
        headlines={headlines}
        onConfirm={vi.fn()}
        onCancel={onCancel}
      />
    )
    ;(document.activeElement as HTMLElement).blur()
    expect(document.activeElement).toBe(document.body)
    fireEvent.keyDown(document.body, { key: 'Escape' })
    expect(onCancel).toHaveBeenCalledTimes(1)
  })

  it('cancels once on an Escape pressed inside the dialog', () => {
    const onCancel = vi.fn()
    render(
      <BenchRestartConfirm
        boards={['usb_serial:A']}
        headlines={headlines}
        onConfirm={vi.fn()}
        onCancel={onCancel}
      />
    )
    fireEvent.keyDown(screen.getByRole('button', { name: 'Not now' }), { key: 'Escape' })
    expect(onCancel).toHaveBeenCalledTimes(1)
  })
})
