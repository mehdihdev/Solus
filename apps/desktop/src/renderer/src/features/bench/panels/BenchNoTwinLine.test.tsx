// SOLUSDEV-330 P2-20: the grid-wide no-twin line (live-bench.md §6, "No-twin line"): drawn from
// each part view's CAD link (`cad_node_id`), never from a guess.
import { render, screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import type { BenchPart, PartView } from '../benchScreen.types'
import { BenchNoTwinLine } from './BenchNoTwinLine'

const ONE =
  'No twin: this part is not linked to a CAD node in your workspace. Windows work without one.'
const MANY =
  'No twin: these parts are not linked to a CAD node in your workspace. Windows work without one.'

const part = (id: string, cad: string | null): BenchPart => ({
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
    status: { kind: 'connected', at: null, session_id: null },
    subassembly: null,
    cad_node_id: cad,
    truncated: false
  } satisfies PartView
})

describe('BenchNoTwinLine', () => {
  it('says the singular sentence while one part has no CAD link', () => {
    render(<BenchNoTwinLine parts={[part('imu', null)]} />)
    expect(screen.getByText(ONE)).toBeInTheDocument()
  })

  it('says the plural sentence while several parts have none', () => {
    render(<BenchNoTwinLine parts={[part('imu', null), part('elbow', null)]} />)
    expect(screen.getByText(MANY)).toBeInTheDocument()
    expect(screen.queryByText(ONE)).toBeNull()
  })

  it('draws nothing while every part has a CAD link: the twin draws them', () => {
    const { container } = render(<BenchNoTwinLine parts={[part('imu', 'cad-1')]} />)
    expect(container).toBeEmptyDOMElement()
  })

  it('names only the unlinked parts with a mix', () => {
    const { container } = render(
      <BenchNoTwinLine parts={[part('imu', 'cad-1'), part('elbow', null)]} />
    )
    expect(screen.getByText(ONE)).toBeInTheDocument()
    expect(container.querySelectorAll('p')).toHaveLength(1)
    expect(container).not.toHaveTextContent('later update')
  })

  it('draws nothing on an empty bench', () => {
    const { container } = render(<BenchNoTwinLine parts={[]} />)
    expect(container).toBeEmptyDOMElement()
  })
})
