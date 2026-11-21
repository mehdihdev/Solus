// SOLUSDEV-326 P4 (Design B1): what each wired node says and does.
import { fireEvent, render, screen, within } from '@testing-library/react'
import { expect, it, vi } from 'vitest'
import type { HardwareTopology } from '../../../lib/api/hardwareTopology'
import type { Entity } from '../../../lib/api/resources'
import { RobotWiredView, type RobotWiredViewProps } from './RobotWiredView'

const entity = (id: string, over: Partial<Entity> = {}): Entity => ({
  id,
  name: id,
  type: 'part',
  domain: 'project',
  source_key: id,
  ...over
})
const topology: HardwareTopology = {
  robot_id: 'robot',
  roots: ['pi', 'loose'],
  nodes: [
    { id: 'pi', name: 'pi', role: 'brain', brain_kind: 'onboard', channel: 'ethernet' },
    { id: 'i2c', name: 'I2C-1', role: 'bus' },
    { id: 'imu', name: 'imu', role: 'part' },
    { id: 'odd', name: 'odd', role: 'brain', channel: 'zigbee' },
    { id: 'ssh', name: 'pi4', role: 'brain', brain_kind: 'onboard', channel: 'ssh' },
    { id: 'loose', name: 'loose', role: 'part', presence: 'reviewed evidence; not configured' },
    { id: 'bare', name: 'bare', role: 'part' },
    { id: 'ghost', name: 'ghost', role: 'part' }
  ],
  edges: [
    { id: 'e1', source: 'pi', target: 'i2c' },
    { id: 'e2', source: 'i2c', target: 'imu', address: '0x28' },
    { id: 'e3', source: 'pi', target: 'odd' },
    { id: 'e4', source: 'pi', target: 'bare' },
    { id: 'e5', source: 'pi', target: 'ghost' }
  ]
}
const robot = entity('robot', { name: 'Rover arm', type: 'physical_robot' })
const cad = entity('cad', { name: '<b>Arm</b>', domain: 'mechanical' })
function mount(over: Partial<RobotWiredViewProps> = {}) {
  const props: RobotWiredViewProps = {
    robot,
    topology,
    entities: [
      robot,
      entity('pi'),
      entity('i2c'),
      entity('imu', { properties: { model: 'BNO055' } }),
      entity('odd'),
      entity('loose'),
      entity('bare', { properties: { model: 7 } }),
      cad
    ],
    relations: [{ id: 'same', type: 'same_as', from_entity_id: 'cad', to_entity_id: 'imu' }],
    focusedId: null,
    live: new Set(['pi', 'imu']),
    line: 'robot · 4 parts · connected',
    mode: 'Expert',
    onSelect: vi.fn(),
    onEnter: vi.fn(),
    onBack: vi.fn(),
    ...over
  }
  return { props, ...render(<RobotWiredView {...props} />) }
}
const sub = (id: string): string | null | undefined =>
  screen.getByTestId(`wired-node-${id}`).querySelector('.robot-wired-sub')?.textContent

it('says what each node is on its second line, from what the read and the graph carry', () => {
  mount()
  expect(screen.getByText('Rover arm, as wired')).toBeInTheDocument()
  expect(sub('robot')).toBe('robot · 4 parts · connected')
  expect(sub('pi')).toBe('robot computer · Ethernet')
  // A channel this build has no word for is shown as the read names it.
  expect(sub('odd')).toBe('endpoint · zigbee')
  expect(sub('ssh')).toBe('robot computer · SSH')
  expect(sub('i2c')).toBe('bus on pi')
  expect(sub('imu')).toBe('BNO055 · 0x28')
  expect(sub('loose')).toBe('reviewed evidence; not configured')
  expect(sub('bare')).toBe('part')
})

it('marks only a streaming part live', () => {
  mount()
  expect(within(screen.getByTestId('wired-node-imu')).getByText('live')).toBeInTheDocument()
  expect(within(screen.getByTestId('wired-node-pi')).queryByText('live')).toBeNull()
})

it('selects on click, opens a brain or bus on double-click or →, and never opens the robot', () => {
  const { props } = mount()
  fireEvent.click(screen.getByRole('button', { name: 'Select imu' }))
  expect(props.onSelect).toHaveBeenLastCalledWith(props.entities[3])
  fireEvent.click(screen.getByRole('button', { name: 'Select Rover arm' }))
  expect(props.onSelect).toHaveBeenLastCalledWith(robot)
  fireEvent.doubleClick(screen.getByRole('button', { name: 'Select pi' }))
  expect(props.onEnter).toHaveBeenLastCalledWith(props.entities[1])
  fireEvent.keyDown(screen.getByRole('button', { name: 'Select I2C-1' }), { key: 'ArrowRight' })
  expect(props.onEnter).toHaveBeenLastCalledWith(props.entities[2])
  fireEvent.doubleClick(screen.getByRole('button', { name: 'Select Rover arm' }))
  fireEvent.keyDown(screen.getByRole('button', { name: 'Select Rover arm' }), { key: 'ArrowRight' })
  expect(props.onEnter).toHaveBeenCalledTimes(2)
})

it('goes up a level on ← from any wired node, and keeps both arrows from scrolling', () => {
  const { props } = mount()
  // fireEvent returns false when the handler called preventDefault.
  expect(
    fireEvent.keyDown(screen.getByRole('button', { name: 'Select imu' }), { key: 'ArrowLeft' })
  ).toBe(false)
  expect(
    fireEvent.keyDown(screen.getByRole('button', { name: 'Select Rover arm' }), {
      key: 'ArrowLeft'
    })
  ).toBe(false)
  expect(props.onBack).toHaveBeenCalledTimes(2)
  expect(
    fireEvent.keyDown(screen.getByRole('button', { name: 'Select pi' }), { key: 'ArrowRight' })
  ).toBe(false)
  expect(
    fireEvent.keyDown(screen.getByRole('button', { name: 'Select pi' }), { key: 'Enter' })
  ).toBe(true)
  expect(props.onBack).toHaveBeenCalledTimes(2)
})

it('draws a node the snapshot does not hold, but lets nobody select it', () => {
  const { props } = mount()
  expect(screen.getByRole('button', { name: 'Select ghost' })).toBeDisabled()
  fireEvent.click(screen.getByRole('button', { name: 'Select ghost' }))
  expect(props.onSelect).not.toHaveBeenCalled()
})

it('lists the design nodes it links to as text, and selects one on click', () => {
  const { props } = mount()
  const links = within(screen.getByRole('region', { name: 'Design nodes it links to' }))
  // A name is ingested text: it is shown, never parsed.
  fireEvent.click(links.getByText('<b>Arm</b>'))
  expect(links.getByText('CAD · same as · imu')).toBeInTheDocument()
  expect(props.onSelect).toHaveBeenLastCalledWith(cad)
})

it('leaves no hole when nothing links to it, and explains itself only in Guide mode', () => {
  const { rerender, props } = mount({ relations: [] })
  expect(screen.queryByRole('region')).toBeNull()
  expect(screen.queryByText(/Taken from what was onboarded/)).toBeNull()
  rerender(<RobotWiredView {...props} mode="Guide" />)
  expect(screen.getByText(/A part on two brains gets a line from each/)).toBeInTheDocument()
})
