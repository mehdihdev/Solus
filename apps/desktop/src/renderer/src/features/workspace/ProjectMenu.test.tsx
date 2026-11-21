// The project ⋯ menu (SOLUSDEV-242, moved for SOLUSDEV-317): actions, the
// owner-only Delete (ADR-025), and the toast on a failed archive.
import { describe, it, expect, vi } from 'vitest'
import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { menuPlacement, ProjectMenu } from './ProjectMenu'
import type { Project } from '../../lib/api/resources'
import type { HomeActions } from './useHomeData'

const PROJECT: Project = {
  id: 'p1',
  team_id: 't1',
  name: 'Rover MK2',
  description: null,
  archived_at: null,
  created_at: '',
  updated_at: ''
}

function actions(archived: boolean): HomeActions {
  return {
    archiveProject: vi.fn().mockResolvedValue(archived),
    deleteProject: vi.fn().mockResolvedValue(true),
    editProject: vi.fn()
  } as unknown as HomeActions
}

async function openMenu(): Promise<void> {
  await userEvent.click(screen.getByRole('button', { name: 'Project actions for Rover MK2' }))
}

describe('ProjectMenu', () => {
  it('archives, and reports a failed archive by name', async () => {
    const a = actions(false)
    const onActionFailed = vi.fn()
    render(<ProjectMenu project={PROJECT} canDelete actions={a} onActionFailed={onActionFailed} />)
    await openMenu()
    await userEvent.click(screen.getByRole('menuitem', { name: 'Archive' }))
    expect(a.archiveProject).toHaveBeenCalledWith('p1')
    await vi.waitFor(() =>
      expect(onActionFailed).toHaveBeenCalledWith('Couldn\'t archive "Rover MK2".')
    )
  })

  it('deletes only after the confirm dialog', async () => {
    const a = actions(true)
    render(<ProjectMenu project={PROJECT} canDelete actions={a} onActionFailed={vi.fn()} />)
    await openMenu()
    await userEvent.click(screen.getByRole('menuitem', { name: 'Delete' }))
    expect(a.deleteProject).not.toHaveBeenCalled()
    await userEvent.click(screen.getByRole('button', { name: /^delete project$/i }))
    expect(a.deleteProject).toHaveBeenCalledWith('p1')
  })

  it('hides Delete without the owner role', async () => {
    render(
      <ProjectMenu
        project={PROJECT}
        canDelete={false}
        actions={actions(true)}
        onActionFailed={vi.fn()}
      />
    )
    await openMenu()
    expect(screen.getByRole('menuitem', { name: 'Edit details' })).toBeInTheDocument()
    expect(screen.queryByRole('menuitem', { name: 'Delete' })).toBeNull()
  })

  it('edits the project’s ROS 2 settings: prefilled from the project, only the change saved', async () => {
    const a = actions(true)
    vi.mocked(a.editProject).mockResolvedValue(true)
    const project: Project = {
      ...PROJECT,
      settings: { ros_domain_id: 42, ros_middleware: 'rmw_zenoh_cpp' }
    }
    render(<ProjectMenu project={project} canDelete actions={a} onActionFailed={vi.fn()} />)
    await openMenu()
    await userEvent.click(screen.getByRole('menuitem', { name: 'Edit details' }))
    expect(screen.getByLabelText('Middleware')).toHaveValue('rmw_zenoh_cpp')
    const domain = screen.getByLabelText('Domain ID')
    expect(domain).toHaveValue('42')
    await userEvent.clear(domain)
    await userEvent.type(domain, '7')
    await userEvent.click(screen.getByRole('button', { name: 'Save' }))
    expect(a.editProject).toHaveBeenCalledWith('p1', 'Rover MK2', '', { ros_domain_id: 7 })
  })

  it('renders the menu outside the clipping table, at a fixed position', async () => {
    const { container } = render(
      <div style={{ overflowX: 'auto' }}>
        <ProjectMenu project={PROJECT} canDelete actions={actions(true)} onActionFailed={vi.fn()} />
      </div>
    )
    await openMenu()
    const menu = screen.getByRole('menu')
    expect(container.contains(menu)).toBe(false)
    expect(menu.style.position).toBe('fixed')
  })

  it('keeps menu clicks from reaching the row', async () => {
    const onRow = vi.fn()
    render(
      <div onClick={onRow}>
        <ProjectMenu project={PROJECT} canDelete actions={actions(true)} onActionFailed={vi.fn()} />
      </div>
    )
    await openMenu()
    await userEvent.click(screen.getByRole('menuitem', { name: 'Edit details' }))
    expect(onRow).not.toHaveBeenCalled()
  })
})

describe('menuPlacement', () => {
  it('opens below the ⋯, right-aligned to it', () => {
    expect(menuPlacement({ top: 100, bottom: 120, right: 900 }, 800, 1000)).toEqual({
      right: 100,
      top: 124
    })
  })

  it('flips above the ⋯ when the window has no room below', () => {
    expect(menuPlacement({ top: 740, bottom: 760, right: 900 }, 800, 1000)).toEqual({
      right: 100,
      bottom: 64
    })
  })
})
