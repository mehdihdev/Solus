// SOLUSDEV-330 P8-21: the joint zero's write (docs/schemas/hardware-config.md "Joint zero"). The
// zero and the direction are two numbers of the part's `component.calibration.values`, each with
// provenance `{by: user}`, written through onboarding's config route with the read version as
// If-Match; a value past the bounds is refused before any request, and Clear removes only them.
import { describe, expect, it, vi, type Mock } from 'vitest'
import { ApiError } from '../../../lib/api/envelope.types'
import type { EntityHardwareConfig, EntityHardwareConfigOut } from '../../../lib/api/hardware'
import type { MeasureLimitClient } from '../windows/MeasureLimitForm'
import {
  parseTwinZero,
  readTwinZero,
  twinZeroUnit,
  withTwinZero,
  writeTwinZero,
  type TwinZeroRead
} from './twinZeroWrite'

const PROJECT = 'p1'
const PART = '00000000-0000-4000-8000-000000000041'
const ZERO_MARK = 'component.calibration.values.twin_zero'
const DIRECTION_MARK = 'component.calibration.values.twin_direction'

const config = (calibration: unknown = null): EntityHardwareConfig =>
  ({
    schema_version: 2,
    entity_id: PART,
    component: { lifecycle: 'planned', telemetry: [], calibration, limits: { values: { a: 1 } } },
    provenance: { 'component.telemetry': { by: 'user' } }
  }) as EntityHardwareConfig
const out = (doc: EntityHardwareConfig | null, version = 7): EntityHardwareConfigOut => ({
  entry_id: 'e1',
  entity_id: PART,
  version,
  config: doc
})
interface TzwFake {
  get: Mock<() => Promise<EntityHardwareConfigOut>>
  put: Mock<() => Promise<EntityHardwareConfigOut>>
  client: MeasureLimitClient
}

const fake = (got: EntityHardwareConfigOut, putError?: unknown): TzwFake => {
  const get = vi.fn(async () => got)
  const put = vi.fn(async () => {
    if (putError !== undefined) throw putError
    return got
  })
  return { get, put, client: { get, put } as unknown as MeasureLimitClient }
}
const readOf = (doc: EntityHardwareConfig | null): TwinZeroRead => ({
  version: 7,
  config: doc,
  zero: null,
  direction: 1,
  repoOwned: false,
  isSet: false
})

describe('twinZeroUnit and parseTwinZero', () => {
  it('reads degrees for a revolute joint and millimetres for a prismatic one', () => {
    expect(twinZeroUnit('revolute')).toBe('°')
    expect(twinZeroUnit('prismatic')).toBe('mm')
  })

  it.each([
    ['12.5', 'revolute', 12.5],
    [' -360 ', 'revolute', -360],
    ['360', 'revolute', 360],
    ['0', 'revolute', 0],
    ['10000', 'prismatic', 10_000],
    ['-10000', 'prismatic', -10_000],
    ['1e3', 'prismatic', 1000],
    ['.5', 'prismatic', 0.5]
  ] as const)('reads %s on a %s joint as %s', (text, kind, value) => {
    expect(parseTwinZero(text, kind)).toBe(value)
  })

  it.each([
    ['360.1', 'revolute'],
    ['-361', 'revolute'],
    ['1e3', 'revolute'],
    ['10000.5', 'prismatic'],
    ['', 'revolute'],
    ['   ', 'prismatic'],
    ['abc', 'revolute'],
    ['Infinity', 'revolute'],
    ['NaN', 'prismatic'],
    ['0x10', 'revolute'],
    ['1e400', 'prismatic'],
    ['12°', 'revolute']
  ] as const)('refuses %s on a %s joint', (text, kind) => {
    expect(parseTwinZero(text, kind)).toBeNull()
  })
})

describe('withTwinZero', () => {
  it('creates the calibration with both keys and marks each `user` when it is null', () => {
    const next = withTwinZero(config(null), { zero: 12, direction: -1 })
    expect(next?.component?.calibration).toEqual({
      values: { twin_zero: 12, twin_direction: -1 },
      owner: 'solus'
    })
    expect(next?.provenance).toEqual({
      'component.telemetry': { by: 'user' },
      [ZERO_MARK]: { by: 'user' },
      [DIRECTION_MARK]: { by: 'user' }
    })
    expect(next?.component?.limits).toEqual({ values: { a: 1 } })
  })

  it('leaves every other calibration key as it was, and changes nothing it was given', () => {
    const calibration = { mode: 'degrees', values: { offset: 3, twin_zero: 1 }, owner: 'solus' }
    const before = config(calibration)
    const frozen = JSON.stringify(before)
    const next = withTwinZero(before, { zero: -4.5, direction: 1 })
    expect(next?.component?.calibration).toEqual({
      mode: 'degrees',
      values: { offset: 3, twin_zero: -4.5, twin_direction: 1 },
      owner: 'solus'
    })
    expect(JSON.stringify(before)).toBe(frozen)
  })

  it('clears only the two keys and their marks', () => {
    const calibration = { values: { offset: 3, twin_zero: 9, twin_direction: -1 }, owner: 'solus' }
    const doc = {
      ...config(calibration),
      provenance: {
        [ZERO_MARK]: { by: 'user' },
        [DIRECTION_MARK]: { by: 'user' },
        x: { by: 'user' }
      }
    } as EntityHardwareConfig
    const next = withTwinZero(doc, null)
    expect(next?.component?.calibration).toEqual({ values: { offset: 3 }, owner: 'solus' })
    expect(next?.provenance).toEqual({ x: { by: 'user' } })
  })

  it('clears a null calibration to itself', () => {
    expect(withTwinZero(config(null), null)?.component?.calibration).toBeNull()
  })

  it('invents no component', () => {
    const bare = { schema_version: 2, entity_id: PART } as EntityHardwareConfig
    expect(withTwinZero(bare, { zero: 1, direction: 1 })).toBeNull()
  })
})

describe('readTwinZero', () => {
  it('reads the version, the zero, the direction and whether either is set', async () => {
    const doc = config({ values: { twin_zero: 15, twin_direction: -1 }, owner: 'solus' })
    const { client, get } = fake(out(doc, 4))
    expect(await readTwinZero(client, PROJECT, PART)).toEqual({
      version: 4,
      config: doc,
      zero: 15,
      direction: -1,
      repoOwned: false,
      isSet: true
    })
    expect(get).toHaveBeenCalledWith(PROJECT, PART)
  })

  it('reads 1 for an unset or odd direction, and nothing set on a null calibration', async () => {
    const odd = config({ values: { twin_direction: 2 }, owner: 'solus' })
    expect(await readTwinZero(fake(out(odd)).client, PROJECT, PART)).toMatchObject({
      zero: null,
      direction: 1,
      isSet: true
    })
    expect(await readTwinZero(fake(out(config(null))).client, PROJECT, PART)).toMatchObject({
      zero: null,
      direction: 1,
      repoOwned: false,
      isSet: false
    })
    expect(await readTwinZero(fake(out(null)).client, PROJECT, PART)).toMatchObject({
      config: null,
      isSet: false
    })
  })

  it('says a calibration its repo owns', async () => {
    const doc = config({ values: {}, owner: 'repo' })
    expect(await readTwinZero(fake(out(doc)).client, PROJECT, PART)).toMatchObject({
      repoOwned: true
    })
  })
})

describe('writeTwinZero', () => {
  it('writes the config back with the read version as If-Match', async () => {
    const { client, put } = fake(out(config(null)))
    const outcome = await writeTwinZero(client, PROJECT, PART, readOf(config(null)), {
      zero: 3,
      direction: 1
    })
    expect(outcome).toBe('saved')
    expect(put).toHaveBeenCalledWith(
      PROJECT,
      PART,
      withTwinZero(config(null), { zero: 3, direction: 1 }),
      7
    )
  })

  it.each([409, 412])('answers `conflict` on a %s', async (status) => {
    const { client } = fake(out(config(null)), new ApiError(status, 'conflict', 'changed'))
    const change = { zero: 3, direction: 1 } as const
    expect(await writeTwinZero(client, PROJECT, PART, readOf(config(null)), change)).toBe(
      'conflict'
    )
  })

  it.each([
    ['a 403', new ApiError(403, 'forbidden', 'no')],
    ['a 422', new ApiError(422, 'validation_error', 'bad')],
    ['a network error', new TypeError('offline')]
  ])('answers `refused` on %s', async (_name, error) => {
    const { client } = fake(out(config(null)), error)
    expect(await writeTwinZero(client, PROJECT, PART, readOf(config(null)), null)).toBe('refused')
  })

  it('writes nothing for a config with no component or a calibration its repo owns', async () => {
    const { client, put } = fake(out(null))
    const change = { zero: 3, direction: 1 } as const
    expect(await writeTwinZero(client, PROJECT, PART, readOf(null), change)).toBe('refused')
    const owned = { ...readOf(config({ values: {}, owner: 'repo' })), repoOwned: true }
    expect(await writeTwinZero(client, PROJECT, PART, owned, change)).toBe('refused')
    expect(put).not.toHaveBeenCalled()
  })
})
