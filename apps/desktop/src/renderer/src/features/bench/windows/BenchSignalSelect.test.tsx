// SOLUSDEV-330 P2-17: a window's signal select (live-bench.md §6, "Signal dropdown") and the
// default signal: the stored pick, else the first primary, else the kind's own, else the first.
import { fireEvent, render, screen } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import type { PartSignal } from '../benchScreen.types'
import { BenchSignalSelect } from './BenchSignalSelect'
import { pickedSignal, signalOptions } from './benchWindowData'

const signal = (name: string, label: string, extra: Partial<PartSignal> = {}): PartSignal => ({
  deviceId: 'bus/elbow',
  signal: name,
  label,
  unit: null,
  display: 'plot',
  range: null,
  role: null,
  live: true,
  commanded: null,
  ...extra
})

const CURRENT = signal('elbow.current', 'Current')
const POSITION = signal('elbow.position', 'Position')
const TEMPERATURE = signal('elbow.temperature', 'Temperature', { role: 'primary' })

describe('BenchSignalSelect', () => {
  it('is a native select named for its part, its options the signal labels', () => {
    render(
      <BenchSignalSelect
        partName="elbow"
        options={signalOptions([POSITION, CURRENT])}
        value="elbow.position"
        onChange={vi.fn()}
      />
    )
    const select = screen.getByRole('combobox', { name: 'Signal for elbow' })
    expect(select.tagName).toBe('SELECT')
    const options = screen.getAllByRole('option').map((option) => option.textContent)
    expect(options).toEqual(['Position', 'Current'])
    expect(select).toHaveValue('elbow.position')
  })

  it('reports the picked signal', () => {
    const onChange = vi.fn()
    render(
      <BenchSignalSelect
        partName="elbow"
        options={signalOptions([POSITION, CURRENT])}
        value="elbow.position"
        onChange={onChange}
      />
    )
    fireEvent.change(screen.getByRole('combobox'), { target: { value: 'elbow.current' } })
    expect(onChange).toHaveBeenCalledWith('elbow.current')
  })

  it('renders names as text', () => {
    render(
      <BenchSignalSelect
        partName="<b>arm</b>"
        options={signalOptions([signal('x.<i>y</i>', '<i>y</i>')])}
        value="x.<i>y</i>"
        onChange={vi.fn()}
      />
    )
    expect(screen.getByRole('combobox', { name: 'Signal for <b>arm</b>' })).toBeInTheDocument()
    expect(screen.getByRole('option')).toHaveTextContent('<i>y</i>')
  })
})

describe('pickedSignal', () => {
  const options = signalOptions([CURRENT, POSITION, TEMPERATURE])

  it('keeps the stored pick when the part still has it', () => {
    expect(pickedSignal(options, 'elbow.current', 'position')).toBe('elbow.current')
  })

  it('ignores a stored pick the part no longer has', () => {
    expect(pickedSignal(options, 'elbow.load', 'position')).toBe('elbow.temperature')
  })

  it('takes the first primary signal, else the kind’s own, else the first', () => {
    expect(pickedSignal(options, undefined, 'position')).toBe('elbow.temperature')
    const plain = signalOptions([CURRENT, POSITION])
    expect(pickedSignal(plain, undefined, 'position')).toBe('elbow.position')
    expect(pickedSignal(plain, undefined, null)).toBe('elbow.current')
  })

  it('is null with no signal', () => {
    expect(pickedSignal([], 'elbow.position', 'position')).toBeNull()
  })
})
