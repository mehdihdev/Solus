// SOLUSDEV-330 P9 live record item 11: a `session` item whose session ended (stopped over REST,
// not from the bench) keeps its row and its parts' greyed windows (live-bench.md §6, "Nothing
// leaves the bench on its own"), but its own connection ended: the row is not `Connected`, even
// while another session (a replay of the same parts) makes the part views say connected.
import { fireEvent, render, screen, within } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import type { BenchSession } from '../../../lib/api/resources'
import type { BenchItem, PartView } from '../benchScreen.types'
import { benchParts } from '../layout/benchBoardModel'
import { BenchPicker } from './BenchPicker'

const SIM = 'sim-session'
const REPLAY = 'replay-session'
const PARTS = ['servo 1', 'servo 2']

const view = (id: string): PartView =>
  ({
    entity_id: id,
    name: id,
    model: null,
    root_id: 'arm',
    robot_id: 'arm',
    robot_name: 'Fake arm',
    robot_in_graph: true,
    in_graph: true,
    plain: false,
    device_keys: [],
    channels: [],
    limits: [],
    bands: [],
    // the replay carries the parts now: the part views say connected, through it
    status: { kind: 'connected', at: null, session_id: REPLAY },
    subassembly: null,
    cad_node_id: null,
    truncated: false
  }) as PartView

const session = (id: string, status: BenchSession['status'], label: string): BenchSession =>
  ({
    id,
    mode: 'sim',
    status,
    link: 'connected',
    label,
    mine: true,
    part_ids: PARTS,
    subject: null,
    recording: null
  }) as unknown as BenchSession

function renderPicker(simStatus: BenchSession['status']): HTMLElement {
  const items: BenchItem[] = [{ id: SIM, kind: 'session', via: 'sol', added_at: 1 }]
  const views = PARTS.map(view)
  const sessions = [
    session(SIM, simStatus, 'Gazebo p9_arm/fake_arm'),
    session(REPLAY, 'active', 'Replay')
  ]
  render(
    <BenchPicker
      items={items}
      views={views}
      parts={benchParts({ items }, views, sessions).parts}
      sessions={sessions}
      findingsByPart={new Map()}
      onChoose={vi.fn()}
      onTakeOff={vi.fn()}
      onTakeOffPart={vi.fn()}
    />
  )
  fireEvent.click(screen.getByRole('button', { name: 'Gazebo p9_arm/fake_arm' }))
  return screen.getByRole('dialog', { name: 'Gazebo p9_arm/fake_arm' })
}

describe('BenchPicker: a session item whose session ended', () => {
  it('reads Not connected with a hollow ring, its parts too, though another session carries them', () => {
    const list = renderPicker('ended')
    const row = within(list).getAllByRole('listitem')[0]
    expect(row).toHaveTextContent('Gazebo p9_arm/fake_arm')
    expect(row).not.toHaveTextContent('Connected')
    expect(row).toHaveTextContent('Not connected')
    expect(row.querySelector('[data-status="connected"]')).toBeNull()
    expect(row.querySelector('[data-status="not_connected"]')).not.toBeNull()
  })

  it('still reads the part views while its own session is open', () => {
    const list = renderPicker('active')
    const row = within(list).getAllByRole('listitem')[0]
    expect(row).toHaveTextContent('Connected')
    expect(row).not.toHaveTextContent('Not connected')
  })
})
