// SOLUSDEV-330 W1 ruling 6: a busy answer carries the program the server names (its details row,
// bounded as the server bounds it) and the server's own sentence, so the bench can say it.
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { ApiError } from '../../../lib/api/envelope.types'
import { createBenchSession } from '../../../lib/api/resources'
import type { BenchItem, PartView } from '../benchScreen.types'
import { startBenchItem } from './benchSessionStart'

vi.mock('../../../lib/api/resources', () => ({
  createBenchSession: vi.fn(),
  stopBenchSession: vi.fn()
}))
const create = vi.mocked(createBenchSession)

const ARM = '00000000-0000-4000-8000-000000000010'
const ELBOW = '00000000-0000-4000-8000-000000000012'
const VIEWS = [
  { entity_id: ELBOW, root_id: ARM, name: 'x', plain: false, channels: [] }
] as unknown as PartView[]
const ROBOT: BenchItem = { id: ARM, kind: 'robot', via: 'menu', added_at: 1 }
const SAID = 'screen is using this port. Close it, then try again.'

const busy = (details: unknown[], message = SAID): ApiError =>
  new ApiError(409, 'device_busy', message, details)

beforeEach(() => {
  vi.clearAllMocks()
})

describe('startBenchItem: a busy answer names the program and keeps the sentence', () => {
  it('carries a named program and the server sentence', async () => {
    create.mockRejectedValue(busy([{ device_ref: 'serial:a', holder: null, program: 'screen' }]))
    expect(await startBenchItem('p', ROBOT, VIEWS, [])).toEqual({
      busy: [{ device_ref: 'serial:a', holder: null, program: 'screen' }],
      message: SAID
    })
  })

  it.each([
    ['no program', { device_ref: 'serial:a', holder: null }],
    ['an empty program', { device_ref: 'serial:a', holder: null, program: '' }],
    ['a program that is not a string', { device_ref: 'serial:a', holder: null, program: 42 }],
    [
      'a program past 64 characters',
      { device_ref: 'serial:a', holder: null, program: 'p'.repeat(65) }
    ]
  ])('reads %s as no program', async (_name, row) => {
    create.mockRejectedValue(busy([row]))
    expect(await startBenchItem('p', ROBOT, VIEWS, [])).toEqual({
      busy: [{ device_ref: 'serial:a', holder: null, program: null }],
      message: SAID
    })
  })

  it('keeps no sentence past its bound', async () => {
    create.mockRejectedValue(busy([{ device_ref: 'serial:a', program: 'screen' }], 'x'.repeat(161)))
    expect(await startBenchItem('p', ROBOT, VIEWS, [])).toMatchObject({ message: null })
  })
})
