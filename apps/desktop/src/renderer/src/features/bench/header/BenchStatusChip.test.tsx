// SOLUSDEV-330 P2-18: the header's status chip (live-bench.md §3). Its four texts come from what
// the screen passes (fresh data, open and ended connections); the chip compares nothing itself.
import { render, screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import type { BenchPart, PartView } from '../benchScreen.types'
import { BenchStatusChip } from './BenchStatusChip'

const part = (id: string): BenchPart => ({
  partId: id,
  itemId: id,
  addedAt: 1,
  kind: 'scalar',
  view: {
    entity_id: id,
    name: id,
    model: null,
    root_id: id,
    robot_id: null,
    robot_name: null,
    robot_in_graph: null,
    in_graph: true,
    plain: false,
    device_keys: [],
    channels: [],
    limits: [],
    bands: [],
    status: { kind: 'connected', at: null, session_id: 's1' },
    subassembly: null,
    cad_node_id: null,
    truncated: false
  } satisfies PartView
})

const six = ['a', 'b', 'c', 'd', 'e', 'f'].map(part)

describe('BenchStatusChip', () => {
  it('reads Live · 1 part with a pulsing dot when a part has fresh data', () => {
    render(
      <BenchStatusChip
        parts={[part('imu')]}
        freshPartIds={new Set(['imu'])}
        openConnections={1}
        endedConnections={0}
      />
    )
    const chip = screen.getByText('Live · 1 part').closest('[data-tone]')
    expect(chip).toHaveAttribute('data-tone', 'ok')
    expect(chip?.querySelector('.bench-status-chip__dot[data-live]')).not.toBeNull()
  })

  it('counts a greyed part in Live · 6 parts', () => {
    render(
      <BenchStatusChip
        parts={six}
        freshPartIds={new Set(['a'])}
        openConnections={2}
        endedConnections={0}
      />
    )
    expect(screen.getByText('Live · 6 parts')).toBeInTheDocument()
  })

  it('reads Connected · no data yet while a connection is open and nothing has arrived', () => {
    render(
      <BenchStatusChip
        parts={[part('imu')]}
        freshPartIds={new Set()}
        stalePartIds={new Set()}
        openConnections={1}
        endedConnections={0}
      />
    )
    const chip = screen.getByText('Connected · no data yet').closest('[data-tone]')
    expect(chip).toHaveAttribute('data-tone', 'mut')
    expect(chip?.querySelector('[data-live]')).toBeNull()
  })

  it('reads Not connected, never "no data yet", once data arrived and then stopped', () => {
    // The connection is still open, but the part did send data: the picker's rule (§6).
    render(
      <BenchStatusChip
        parts={[part('imu'), part('elbow')]}
        freshPartIds={new Set()}
        stalePartIds={new Set(['imu'])}
        openConnections={1}
        endedConnections={0}
      />
    )
    const chip = screen.getByText('Not connected').closest('[data-tone]')
    expect(chip).toHaveAttribute('data-tone', 'mut')
    expect(chip).not.toHaveTextContent('no data yet')
  })
})

describe('BenchStatusChip: several parts, ended connections', () => {
  it('stays Live while another part has fresh data, and ignores a stopped part off the bench', () => {
    const { rerender } = render(
      <BenchStatusChip
        parts={[part('imu'), part('elbow')]}
        freshPartIds={new Set(['elbow'])}
        stalePartIds={new Set(['imu'])}
        openConnections={1}
        endedConnections={0}
      />
    )
    expect(screen.getByText('Live · 2 parts')).toBeInTheDocument()
    rerender(
      <BenchStatusChip
        parts={[part('imu')]}
        freshPartIds={new Set()}
        stalePartIds={new Set(['elsewhere'])}
        openConnections={1}
        endedConnections={0}
      />
    )
    expect(screen.getByText('Connected · no data yet')).toBeInTheDocument()
  })

  it('reads Not connected with no connection at all', () => {
    render(
      <BenchStatusChip
        parts={[part('imu')]}
        freshPartIds={new Set()}
        openConnections={0}
        endedConnections={0}
      />
    )
    expect(screen.getByText('Not connected').closest('[data-tone]')).toHaveAttribute(
      'data-tone',
      'mut'
    )
  })

  it('reads Session ended when every connection the bench had has ended', () => {
    render(
      <BenchStatusChip
        parts={[part('imu')]}
        freshPartIds={new Set()}
        openConnections={0}
        endedConnections={2}
      />
    )
    expect(screen.getByText('Session ended')).toBeInTheDocument()
  })

  it('ignores a fresh id of a part that is not on the bench', () => {
    render(
      <BenchStatusChip
        parts={[part('imu')]}
        freshPartIds={new Set(['elsewhere'])}
        openConnections={0}
        endedConnections={0}
      />
    )
    expect(screen.getByText('Not connected')).toBeInTheDocument()
  })
})
