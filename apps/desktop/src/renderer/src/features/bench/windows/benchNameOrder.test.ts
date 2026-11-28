// SOLUSDEV-330 P2 fixes (entries 234 and 237): one natural order for the names the bench lists:
// a robot's parts (`servo 2` before `servo 10`, ties by id) and finding tags (`F2` before `F10`).
import { describe, expect, it } from 'vitest'
import { compareNames, inPartOrder } from './benchNameOrder'

interface Named {
  id: string
  name: string
}

const ids = (rows: readonly Named[]): string[] => rows.map((row) => row.id)
const byName = (rows: readonly Named[]): Named[] =>
  inPartOrder(
    rows,
    (row) => row.name,
    (row) => row.id
  )

describe('inPartOrder', () => {
  it('orders names with numbers by their numbers', () => {
    const rows = [
      { id: 'c', name: 'servo 10' },
      { id: 'b', name: 'servo 2' },
      { id: 'a', name: 'servo 1' }
    ]
    expect(byName(rows).map((row) => row.name)).toEqual(['servo 1', 'servo 2', 'servo 10'])
  })

  it('orders the live check parts naturally, whatever the server sent', () => {
    const names = ['servo 1', 'servo 2', 'servo 4', 'servo 3', 'servo 6', 'actuator 5']
    const rows = names.map((name, index) => ({ id: String(index), name }))
    expect(byName(rows).map((row) => row.name)).toEqual([
      'actuator 5',
      'servo 1',
      'servo 2',
      'servo 3',
      'servo 4',
      'servo 6'
    ])
  })

  it('breaks a tie of names by id, and ignores case', () => {
    const rows = [
      { id: 'z', name: 'Elbow' },
      { id: 'a', name: 'elbow' },
      { id: 'm', name: 'base' }
    ]
    expect(ids(byName(rows))).toEqual(['m', 'a', 'z'])
  })

  it('returns a new array and leaves its input alone', () => {
    const rows = [
      { id: 'b', name: 'b' },
      { id: 'a', name: 'a' }
    ]
    const sorted = byName(rows)
    expect(sorted).not.toBe(rows)
    expect(ids(rows)).toEqual(['b', 'a'])
    expect(byName([])).toEqual([])
  })
})

describe('compareNames', () => {
  it('orders finding tags by their numbers', () => {
    expect(['F10', 'F2', 'F1'].sort(compareNames)).toEqual(['F1', 'F2', 'F10'])
  })
})
