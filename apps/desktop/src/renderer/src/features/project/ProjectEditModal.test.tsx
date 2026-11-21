// Edit-project modal (SOLUSDEV-164): rename and re-describe a project from its
// Overview hub — and set its ROS 2 domain ID and middleware (SOLUSDEV-326).
import { describe, it, expect, vi } from 'vitest'
import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { ProjectEditModal } from './ProjectEditModal'
import type { ProjectSettings } from '../../lib/api/resources'

describe('ProjectEditModal', () => {
  it('prefills the current name and description', () => {
    render(
      <ProjectEditModal
        initialName="Rover MK2"
        initialDescription="a quadruped"
        onClose={vi.fn()}
        onSubmit={vi.fn()}
      />
    )
    expect(screen.getByLabelText('Project name')).toHaveValue('Rover MK2')
    expect(screen.getByLabelText('Description')).toHaveValue('a quadruped')
  })

  it('submits the edited name and description', async () => {
    const onSubmit = vi.fn().mockResolvedValue(true)
    const onClose = vi.fn()
    render(
      <ProjectEditModal
        initialName="Rover MK2"
        initialDescription=""
        onClose={onClose}
        onSubmit={onSubmit}
      />
    )
    const name = screen.getByLabelText('Project name')
    await userEvent.clear(name)
    await userEvent.type(name, 'Rover MK3')
    await userEvent.type(screen.getByLabelText('Description'), 'a hexapod')
    await userEvent.click(screen.getByRole('button', { name: 'Save' }))
    expect(onSubmit).toHaveBeenCalledWith('Rover MK3', 'a hexapod', undefined)
    await waitFor(() => expect(onClose).toHaveBeenCalled())
  })

  it('does not submit an empty name', async () => {
    const onSubmit = vi.fn().mockResolvedValue(true)
    render(
      <ProjectEditModal
        initialName="Rover MK2"
        initialDescription=""
        onClose={vi.fn()}
        onSubmit={onSubmit}
      />
    )
    await userEvent.clear(screen.getByLabelText('Project name'))
    await userEvent.click(screen.getByRole('button', { name: 'Save' }))
    expect(onSubmit).not.toHaveBeenCalled()
  })

  it('keeps the modal open and shows an error when the save fails', async () => {
    const onSubmit = vi.fn().mockResolvedValue(false)
    const onClose = vi.fn()
    render(
      <ProjectEditModal
        initialName="Rover MK2"
        initialDescription=""
        onClose={onClose}
        onSubmit={onSubmit}
      />
    )
    await userEvent.click(screen.getByRole('button', { name: 'Save' }))
    expect(await screen.findByText(/couldn't save/i)).toBeInTheDocument()
    expect(onClose).not.toHaveBeenCalled()
  })

  describe('ROS 2 settings (SOLUSDEV-326)', () => {
    function open(
      initialSettings: ProjectSettings,
      saved = true
    ): { onSubmit: ReturnType<typeof vi.fn>; onClose: ReturnType<typeof vi.fn> } {
      const onSubmit = vi.fn().mockResolvedValue(saved)
      const onClose = vi.fn()
      render(
        <ProjectEditModal
          initialName="Rover MK2"
          initialDescription=""
          initialSettings={initialSettings}
          onClose={onClose}
          onSubmit={onSubmit}
        />
      )
      return { onSubmit, onClose }
    }
    const save = (): Promise<void> => userEvent.click(screen.getByRole('button', { name: 'Save' }))

    it('renders the current values', () => {
      open({ ros_domain_id: 42, ros_middleware: 'rmw_cyclonedds_cpp' })
      expect(screen.getByLabelText('Domain ID')).toHaveValue('42')
      expect(screen.getByLabelText('Middleware')).toHaveValue('rmw_cyclonedds_cpp')
    })

    it('renders unset values as empty and "ROS default", offering the four middlewares', () => {
      open({})
      expect(screen.getByLabelText('Domain ID')).toHaveValue('')
      expect(screen.getByLabelText('Middleware')).toHaveValue('')
      expect(screen.getAllByRole('option').map((o) => o.textContent)).toEqual([
        'ROS default',
        'Fast DDS (rmw_fastrtps_cpp)',
        'Cyclone DDS (rmw_cyclonedds_cpp)',
        'Connext (rmw_connextdds)',
        'Zenoh (rmw_zenoh_cpp)'
      ])
    })

    it('saves a changed domain ID alone', async () => {
      const { onSubmit } = open({ ros_middleware: 'rmw_zenoh_cpp' })
      await userEvent.type(screen.getByLabelText('Domain ID'), '0')
      await save()
      expect(onSubmit).toHaveBeenCalledWith('Rover MK2', '', { ros_domain_id: 0 })
    })

    it('saves a changed middleware alone', async () => {
      const { onSubmit } = open({ ros_domain_id: 7 })
      await userEvent.selectOptions(screen.getByLabelText('Middleware'), 'rmw_fastrtps_cpp')
      await save()
      expect(onSubmit).toHaveBeenCalledWith('Rover MK2', '', { ros_middleware: 'rmw_fastrtps_cpp' })
    })

    it('sends null for a cleared field', async () => {
      const { onSubmit } = open({ ros_domain_id: 42, ros_middleware: 'rmw_connextdds' })
      await userEvent.clear(screen.getByLabelText('Domain ID'))
      await userEvent.selectOptions(screen.getByLabelText('Middleware'), '')
      await save()
      expect(onSubmit).toHaveBeenCalledWith('Rover MK2', '', {
        ros_domain_id: null,
        ros_middleware: null
      })
    })

    it('diffs against the settings it opened with, so a live reload never turns a stale field into a change', async () => {
      const onSubmit = vi.fn().mockResolvedValue(true)
      const modal = (settings: ProjectSettings): React.JSX.Element => (
        <ProjectEditModal
          initialName="Rover MK2"
          initialDescription=""
          initialSettings={settings}
          onClose={vi.fn()}
          onSubmit={onSubmit}
        />
      )
      const { rerender } = render(modal({ ros_domain_id: 7 }))
      rerender(modal({ ros_domain_id: 9, ros_middleware: 'rmw_zenoh_cpp' }))
      await save()
      expect(onSubmit).toHaveBeenCalledWith('Rover MK2', '', undefined)
    })

    it.each(['233', '-1', '1.5', 'abc', '1e2'])(
      'refuses the domain ID "%s" before sending',
      async (bad) => {
        const { onSubmit, onClose } = open({})
        await userEvent.type(screen.getByLabelText('Domain ID'), bad)
        await save()
        expect(screen.getByRole('alert')).toHaveTextContent('whole number from 0 to 232')
        expect(onSubmit).not.toHaveBeenCalled()
        expect(onClose).not.toHaveBeenCalled()
      }
    )

    it('accepts the top of the range', async () => {
      const { onSubmit } = open({})
      await userEvent.type(screen.getByLabelText('Domain ID'), '232')
      await save()
      expect(onSubmit).toHaveBeenCalledWith('Rover MK2', '', { ros_domain_id: 232 })
    })

    it('shows a server error and stays open', async () => {
      const { onClose } = open({}, false)
      await userEvent.type(screen.getByLabelText('Domain ID'), '5')
      await save()
      expect(await screen.findByRole('alert')).toHaveTextContent(/couldn't save/i)
      expect(onClose).not.toHaveBeenCalled()
    })
  })
})
