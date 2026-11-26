// Shared workspace modals: submit round-trips, error surfacing, close behavior.
import { describe, it, expect, vi } from 'vitest'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { NameModal, JoinTeamModal, DeleteConfirmModal, ModalShell } from './modals'

describe('ModalShell', () => {
  it('mounts on the document body, so a transformed row cannot trap or overlap it (SOLUSDEV-330)', () => {
    const { container } = render(
      <div style={{ transform: 'translateY(4px)' }} data-testid="row">
        <ModalShell onClose={() => {}} labelledBy="t">
          <h2 id="t">Edit tracked documents</h2>
        </ModalShell>
      </div>
    )
    const dialog = screen.getByRole('dialog', { name: 'Edit tracked documents' })
    expect(container.contains(dialog)).toBe(false)
    expect(dialog.closest('.modal-backdrop-in')?.parentElement).toBe(document.body)
  })

  it('carries the entrance-motion classes on backdrop and card (SOLUSDEV-233)', () => {
    render(
      <ModalShell onClose={vi.fn()}>
        <div>body</div>
      </ModalShell>
    )
    // Portalled to <body> (SOLUSDEV-330), so query the document, not the container.
    expect(document.body.querySelector('.modal-backdrop-in')).not.toBeNull()
    expect(document.body.querySelector('.modal-card-in')).not.toBeNull()
  })

  it('moves focus into the dialog on mount and restores it on close', () => {
    const trigger = document.createElement('button')
    document.body.appendChild(trigger)
    trigger.focus()
    const { unmount } = render(
      <ModalShell onClose={vi.fn()} labelledBy="t">
        <div id="t">Title</div>
        <button>Inside</button>
      </ModalShell>
    )
    expect(screen.getByRole('dialog').contains(document.activeElement)).toBe(true)
    unmount()
    expect(document.activeElement).toBe(trigger)
    trigger.remove()
  })

  it('leaves focus alone when a child already took it (autoFocus)', () => {
    render(
      <ModalShell onClose={vi.fn()}>
        <input aria-label="field" autoFocus />
      </ModalShell>
    )
    expect(screen.getByLabelText('field')).toHaveFocus()
  })

  it('ignores Escape unless closeOnEscape is set (existing modals own theirs)', async () => {
    const onClose = vi.fn()
    render(
      <ModalShell onClose={onClose}>
        <button>Inside</button>
      </ModalShell>
    )
    await userEvent.keyboard('{Escape}')
    expect(onClose).not.toHaveBeenCalled()
  })

  it('calls onClose on Escape when closeOnEscape is set', async () => {
    const onClose = vi.fn()
    render(
      <ModalShell onClose={onClose} closeOnEscape>
        <button>Inside</button>
      </ModalShell>
    )
    await userEvent.keyboard('{Escape}')
    expect(onClose).toHaveBeenCalledTimes(1)
  })

  it('only the topmost of stacked shells handles Escape', async () => {
    const outer = vi.fn()
    const inner = vi.fn()
    render(
      <>
        <ModalShell onClose={outer} closeOnEscape>
          <div>a</div>
        </ModalShell>
        <ModalShell onClose={inner} closeOnEscape>
          <div>b</div>
        </ModalShell>
      </>
    )
    await userEvent.keyboard('{Escape}')
    expect(inner).toHaveBeenCalledTimes(1)
    expect(outer).not.toHaveBeenCalled()
  })

  it('exposes a labelled modal dialog only when labelledBy is given', () => {
    const { rerender } = render(
      <ModalShell onClose={vi.fn()}>
        <div>body</div>
      </ModalShell>
    )
    expect(screen.queryByRole('dialog')).toBeNull()
    rerender(
      <ModalShell onClose={vi.fn()} labelledBy="ttl">
        <h2 id="ttl">My title</h2>
      </ModalShell>
    )
    const dialog = screen.getByRole('dialog', { name: 'My title' })
    expect(dialog).toHaveAttribute('aria-modal', 'true')
  })
})

describe('NameModal', () => {
  it('submits the trimmed value and closes on success', async () => {
    const onSubmit = vi.fn().mockResolvedValue(true)
    const onClose = vi.fn()
    render(<NameModal title="New team" label="Team name" onClose={onClose} onSubmit={onSubmit} />)
    fireEvent.change(screen.getByLabelText('Team name'), { target: { value: '  Rockets  ' } })
    fireEvent.click(screen.getByText('Create'))
    await waitFor(() => expect(onSubmit).toHaveBeenCalledWith('Rockets'))
    await waitFor(() => expect(onClose).toHaveBeenCalled())
  })

  it('shows the error text and stays open when submit fails', async () => {
    const onSubmit = vi.fn().mockResolvedValue(false)
    const onClose = vi.fn()
    render(
      <NameModal
        title="New team"
        label="Team name"
        errorText="Nope."
        onClose={onClose}
        onSubmit={onSubmit}
      />
    )
    fireEvent.change(screen.getByLabelText('Team name'), { target: { value: 'X' } })
    fireEvent.click(screen.getByText('Create'))
    await waitFor(() => expect(screen.getByText('Nope.')).toBeInTheDocument())
    expect(onClose).not.toHaveBeenCalled()
  })

  it('does not submit a blank name', () => {
    const onSubmit = vi.fn().mockResolvedValue(true)
    render(<NameModal title="t" label="Name" onClose={vi.fn()} onSubmit={onSubmit} />)
    fireEvent.click(screen.getByText('Create'))
    expect(onSubmit).not.toHaveBeenCalled()
  })
})

describe('JoinTeamModal', () => {
  it('joins with the trimmed token and closes on success', async () => {
    const onJoin = vi.fn().mockResolvedValue(true)
    const onClose = vi.fn()
    render(<JoinTeamModal onClose={onClose} onJoin={onJoin} />)
    fireEvent.change(screen.getByLabelText('Invite token'), { target: { value: ' tok ' } })
    fireEvent.click(screen.getByText('Join'))
    await waitFor(() => expect(onJoin).toHaveBeenCalledWith('tok'))
    await waitFor(() => expect(onClose).toHaveBeenCalled())
  })

  it('surfaces an error when the token is rejected', async () => {
    const onJoin = vi.fn().mockResolvedValue(false)
    render(<JoinTeamModal onClose={vi.fn()} onJoin={onJoin} />)
    fireEvent.change(screen.getByLabelText('Invite token'), { target: { value: 'bad' } })
    fireEvent.click(screen.getByText('Join'))
    await waitFor(() => expect(screen.getByText(/Couldn't join/)).toBeInTheDocument())
  })
})

describe('DeleteConfirmModal', () => {
  it('confirms deletion and closes on success', async () => {
    const onConfirm = vi.fn().mockResolvedValue(true)
    const onClose = vi.fn()
    render(<DeleteConfirmModal name="Rover" onClose={onClose} onConfirm={onConfirm} />)
    fireEvent.click(screen.getByRole('button', { name: 'Delete project' }))
    await waitFor(() => expect(onConfirm).toHaveBeenCalled())
    await waitFor(() => expect(onClose).toHaveBeenCalled())
  })
})

describe('named refusals (SOLUSDEV-244 / HOME H5)', () => {
  it('NameModal shows a plan limit with the upgrade path instead of "try again"', async () => {
    const onUpgrade = vi.fn()
    const onSubmit = vi
      .fn()
      .mockResolvedValue({ message: "You're at your collaborative-team limit.", upgrade: true })
    render(
      <NameModal
        title="New team"
        label="Team name"
        onClose={vi.fn()}
        onSubmit={onSubmit}
        onUpgrade={onUpgrade}
      />
    )
    await userEvent.type(screen.getByLabelText('Team name'), 'Rockets')
    await userEvent.click(screen.getByRole('button', { name: 'Create' }))
    expect(await screen.findByTestId('plan-limit')).toHaveTextContent('collaborative-team limit')
    await userEvent.click(screen.getByRole('button', { name: 'Upgrade' }))
    expect(onUpgrade).toHaveBeenCalled()
  })

  it('JoinTeamModal names why a token was refused', async () => {
    const onJoin = vi.fn().mockResolvedValue({ message: 'This invite has expired.' })
    render(<JoinTeamModal onClose={vi.fn()} onJoin={onJoin} />)
    await userEvent.type(screen.getByLabelText('Invite token'), 'tok')
    await userEvent.click(screen.getByRole('button', { name: 'Join' }))
    expect(await screen.findByText('This invite has expired.')).toBeInTheDocument()
    expect(screen.queryByTestId('plan-limit')).toBeNull()
  })
})
