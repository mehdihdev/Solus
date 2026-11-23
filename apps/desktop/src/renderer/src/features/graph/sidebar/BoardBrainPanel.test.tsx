import { fireEvent, render, screen } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import type { BoardPanel } from '../../../lib/api/hardware'
import { BoardBrainPanel } from './BoardBrainPanel'

const check = {
  checked_at: 't',
  checked: 3,
  unknown: 0,
  mismatches: [
    { kind: 'pin', code: 'PB1', schematic: 'PB0', net: 'ISENSE', file: 'fw/a.ino', line: 5 }
  ]
}
const full: BoardPanel = {
  board: {
    part_id: 'b1',
    name: 'motor_driver',
    source: 'motor_driver.kicad_pro',
    components: 16,
    nets: 19
  },
  why: 'U1 is a STM32G431CBTx, a programmable chip.',
  pins: [
    { pins: ['PA8'], net: 'M1_PWM', goes_to: [{ refdes: 'U2', value: 'DRV8701', detail: 'IN1' }] },
    { pins: ['PB0'], net: 'ISENSE', goes_to: [{ refdes: 'U2', value: 'DRV8701', detail: 'SO' }] }
  ],
  expected: [
    { role: 'motor', components: ['J1'] },
    { role: 'encoder', components: ['J2'] }
  ],
  limits: [{ quantity: 'current_a', value: 20, unit: 'A', source: 'kicad:R1' }],
  firmware_check: check,
  hardware: { state: 'not_seen' }
}
const headings = (): string[] => screen.getAllByRole('heading').map((h) => h.textContent ?? '')

describe('BoardBrainPanel', () => {
  it('renders the sections in order from a full fixture', () => {
    render(<BoardBrainPanel board={full} />)
    expect(screen.getByText('motor_driver.kicad_pro · 16 components · 19 nets')).toBeTruthy()
    expect(headings()).toEqual([
      'motor_driver',
      'Why it is a brain',
      'Pin map, from the schematic',
      'Expected parts · 2',
      'Firmware check',
      'Hardware'
    ])
    expect(screen.getByText('PA8')).toBeTruthy()
    expect(screen.getByText('DRV8701 · IN1')).toBeTruthy()
    expect(screen.getByText('Limits come from the design: current_a.')).toBeTruthy()
    expect(screen.getByText('1 mismatch')).toBeTruthy()
    expect(screen.getByText('Not seen yet')).toBeTruthy()
  })

  it('tints only the mismatching row, 8% --err', () => {
    render(<BoardBrainPanel board={full} />)
    expect(screen.getByText('PB0').closest('tr')?.className).toContain('board-pin-row--mismatch')
    expect(screen.getByText('PA8').closest('tr')?.className).not.toContain('mismatch')
  })

  it('draws no section whose data is null', () => {
    const none = { ...full, why: null, pins: null, expected: null, limits: null }
    render(<BoardBrainPanel board={{ ...none, firmware_check: null }} />)
    expect(headings()).toEqual(['motor_driver', 'Hardware'])
    expect(screen.queryByText(/Limits come from/)).toBeNull()
  })

  it('draws no limits line when only limits are empty', () => {
    render(<BoardBrainPanel board={{ ...full, limits: [] }} />)
    expect(screen.queryByText(/Limits come from/)).toBeNull()
    expect(screen.getByText('Expected parts · 2')).toBeTruthy()
  })

  it('says checked, no mismatch when the check found nothing', () => {
    render(<BoardBrainPanel board={{ ...full, firmware_check: { ...check, mismatches: [] } }} />)
    expect(screen.getByText('Checked, no mismatch')).toBeTruthy()
    expect(screen.queryByText('Show in code')).toBeNull()
  })

  it('wires Show in schematic and Show in code only when given', () => {
    const onSchematic = vi.fn()
    const onCode = vi.fn()
    const { unmount } = render(<BoardBrainPanel board={full} />)
    expect(screen.queryByText('Show in schematic')).toBeNull()
    unmount()
    render(<BoardBrainPanel board={full} onShowInSchematic={onSchematic} onShowInCode={onCode} />)
    fireEvent.click(screen.getByText('Show in schematic'))
    fireEvent.click(screen.getByText('Show in code'))
    expect(onSchematic).toHaveBeenCalledOnce()
    expect(onCode).toHaveBeenCalledOnce()
  })

  it('renders server text as text, never HTML', () => {
    const evil = '<img src=x onerror=alert(1)>'
    const { container } = render(<BoardBrainPanel board={{ ...full, why: evil }} />)
    expect(container.querySelector('img')).toBeNull()
    expect(screen.getByText(evil)).toBeTruthy()
  })

  it('shows a connected board by its state', () => {
    const hardware = { state: 'connected', device_ref: 'usb:1' }
    render(<BoardBrainPanel board={{ ...full, hardware }} />)
    expect(screen.getByText('Connected')).toBeTruthy()
    expect(screen.queryByText('Not seen yet')).toBeNull()
  })
})
