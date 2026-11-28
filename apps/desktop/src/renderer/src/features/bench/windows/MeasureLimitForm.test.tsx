// SOLUSDEV-330 P5-12: the Set limits form (spec 1.14 W3; decision 25). The unmet limits come from
// the part's check: a `sensor_out_of_range` fact need `<q>.limit` of a measure maps to that
// quantity's config keys. Save reads the part's config, adds the typed numbers under
// `component.limits.values` with `user` provenance, and writes it back with the read version as
// If-Match, through onboarding's own route; no card is posted.
import { act, fireEvent, render, screen, waitFor, type RenderResult } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { api } from '../../../lib/api/client'
import { ApiError } from '../../../lib/api/envelope.types'
import type { EntityHardwareConfig, EntityHardwareConfigOut } from '../../../lib/api/hardware'
import { BENCH_COPY } from '../benchCopy.constants'
import type { PartCheck, UnmetNeed } from '../data/benchChecksApi'
import { MeasureLimitForm, type MeasureLimitClient } from './MeasureLimitForm'
import { unmetLimitKeys } from './measureLimitKeys'

const PROJECT = 'p1'
const PART = '00000000-0000-4000-8000-000000000041'
const { camera } = BENCH_COPY

const need = (
  name: string,
  ruleId = 'sensor_out_of_range',
  kind: UnmetNeed['kind'] = 'fact'
): UnmetNeed => ({
  rule_id: ruleId,
  kind,
  name,
  set_in: null,
  text: `${name} is not set`
})
const check = (unmet: UnmetNeed[]): PartCheck => ({
  part_id: PART,
  root_id: PART,
  channels: [],
  references: [],
  unmet,
  dropped: { off_unit: [], future: [] },
  rules_skipped: 0,
  truncated: false
})

const CONFIG: EntityHardwareConfig = {
  schema_version: 2,
  entity_id: PART,
  component: {
    lifecycle: 'planned',
    telemetry: [],
    limits: { values: { frame_rate_min_hz: 5 } }
  },
  provenance: { 'component.telemetry': { by: 'user' } }
}
const read = (config: EntityHardwareConfig | null, version = 7): EntityHardwareConfigOut => ({
  entry_id: 'e1',
  entity_id: PART,
  version,
  config
})

interface Fake {
  client: MeasureLimitClient
  get: ReturnType<typeof vi.fn>
  put: ReturnType<typeof vi.fn>
}

function fakeClient(out: EntityHardwareConfigOut = read(CONFIG), putError?: unknown): Fake {
  const get = vi.fn(() => Promise.resolve(out))
  const put = vi.fn((_p: string, _e: string, config: EntityHardwareConfig, version: number) =>
    putError === undefined
      ? Promise.resolve({ ...out, version: version + 1, config })
      : Promise.reject(putError)
  )
  return { client: { get, put } as unknown as MeasureLimitClient, get, put }
}

function renderForm(
  missing: Parameters<typeof MeasureLimitForm>[0]['missing'],
  fake: Fake
): RenderResult {
  return render(
    <MeasureLimitForm projectId={PROJECT} partId={PART} missing={missing} client={fake.client} />
  )
}

const open = (): void => {
  fireEvent.click(screen.getByRole('button', { name: camera.setLimits }))
}
const type = (label: string, value: string): void => {
  fireEvent.change(screen.getByLabelText(label), { target: { value } })
}
const save = async (): Promise<void> => {
  await act(async () => {
    fireEvent.click(screen.getByRole('button', { name: camera.save }))
    await Promise.resolve()
  })
}

afterEach(() => {
  vi.restoreAllMocks()
})

describe('unmetLimitKeys', () => {
  it('maps brightness.limit to both brightness keys and frame_rate.limit to its one', () => {
    expect(unmetLimitKeys(check([need('frame_rate.limit'), need('brightness.limit')]))).toEqual([
      'frame_rate_min_hz',
      'brightness_min_pct',
      'brightness_max_pct'
    ])
    expect(unmetLimitKeys(check([need('closest_range.limit')]))).toEqual(['closest_range_min_m'])
  })

  it("ignores another rule's row, a channel need, a position limit and a warn slot", () => {
    expect(
      unmetLimitKeys(
        check([
          need('brightness.limit', 'sensor_frozen'),
          need('frame_rate.limit', 'sensor_out_of_range', 'channel'),
          need('position.limit'),
          need('brightness.warn')
        ])
      )
    ).toEqual([])
  })

  it('reads none for no check and lists a key once', () => {
    expect(unmetLimitKeys(undefined)).toEqual([])
    expect(unmetLimitKeys(check([need('frame_rate.limit'), need('frame_rate.limit')]))).toEqual([
      'frame_rate_min_hz'
    ])
  })
})

describe('MeasureLimitForm', () => {
  it('is a bare Set limits button that opens one field per missing key only', () => {
    renderForm(['frame_rate_min_hz'], fakeClient())
    expect(screen.queryByLabelText(camera.limitLabels.frame_rate_min_hz)).toBeNull()
    open()
    expect(screen.getByLabelText(camera.limitLabels.frame_rate_min_hz)).toBeInTheDocument()
    expect(screen.queryByLabelText(camera.limitLabels.brightness_min_pct)).toBeNull()
    expect(screen.queryByLabelText(camera.limitLabels.closest_range_min_m)).toBeNull()
    expect(screen.getByRole('button', { name: camera.save })).toBeInTheDocument()
  })

  it('closes again on Cancel and sends nothing', () => {
    const fake = fakeClient()
    renderForm(['frame_rate_min_hz'], fake)
    open()
    fireEvent.click(screen.getByRole('button', { name: camera.cancel }))
    expect(screen.queryByLabelText(camera.limitLabels.frame_rate_min_hz)).toBeNull()
    expect(fake.get).not.toHaveBeenCalled()
  })

  it('saves the read config with the new key, its user provenance and the read version', async () => {
    const request = vi.spyOn(api, 'request')
    const fake = fakeClient()
    renderForm(['brightness_min_pct', 'brightness_max_pct'], fake)
    open()
    type(camera.limitLabels.brightness_min_pct, '25')
    await save()
    await screen.findByText(camera.saved)
    expect(fake.get).toHaveBeenCalledWith(PROJECT, PART)
    expect(fake.put).toHaveBeenCalledTimes(1)
    const [project, part, config, version] = fake.put.mock.calls[0] as [
      string,
      string,
      EntityHardwareConfig,
      number
    ]
    expect([project, part, version]).toEqual([PROJECT, PART, 7])
    expect(config.component?.limits?.values).toEqual({
      frame_rate_min_hz: 5,
      brightness_min_pct: 25
    })
    expect(config.provenance).toEqual({
      'component.telemetry': { by: 'user' },
      'component.limits.values.brightness_min_pct': { by: 'user' }
    })
    expect(config.component?.telemetry).toEqual([])
    expect(config.entity_id).toBe(PART)
    // No card and no other request: the two calls are onboarding's route only.
    expect(request).not.toHaveBeenCalled()
    expect(CONFIG.component?.limits?.values).toEqual({ frame_rate_min_hz: 5 })
  })
})

describe('MeasureLimitForm saving', () => {
  it('gives a config whose limits are null exactly { values: {<key>: n} }', async () => {
    const bare: EntityHardwareConfig = {
      ...CONFIG,
      component: { lifecycle: 'planned', telemetry: [], limits: null }
    }
    const fake = fakeClient(read(bare, 3))
    renderForm(['frame_rate_min_hz'], fake)
    open()
    type(camera.limitLabels.frame_rate_min_hz, '10')
    await save()
    await screen.findByText(camera.saved)
    const config = fake.put.mock.calls[0][2] as EntityHardwareConfig
    expect(config.component?.limits).toEqual({ values: { frame_rate_min_hz: 10 } })
    expect(fake.put.mock.calls[0][3]).toBe(3)
  })
})

describe('MeasureLimitForm refusals', () => {
  it.each([409, 412])('reads the conflict line on a %i', async (status) => {
    const fake = fakeClient(read(CONFIG), new ApiError(status, 'conflict', 'changed'))
    renderForm(['frame_rate_min_hz'], fake)
    open()
    type(camera.limitLabels.frame_rate_min_hz, '10')
    await save()
    expect(await screen.findByText(camera.conflict)).toBeInTheDocument()
  })

  it('reads the refused line on any other error, a failed read included', async () => {
    const fake = fakeClient(read(CONFIG), new ApiError(422, 'validation_error', 'bad'))
    const { unmount } = renderForm(['frame_rate_min_hz'], fake)
    open()
    type(camera.limitLabels.frame_rate_min_hz, '10')
    await save()
    expect(await screen.findByText(camera.refused)).toBeInTheDocument()
    unmount()

    const failing = fakeClient()
    failing.get.mockImplementation(() => Promise.reject(new Error('offline')))
    renderForm(['brightness_min_pct'], failing)
    open()
    type(camera.limitLabels.brightness_min_pct, '30')
    await save()
    await waitFor(() => expect(screen.getByText(camera.refused)).toBeInTheDocument())
    expect(failing.put).not.toHaveBeenCalled()
  })

  it('refuses a part with no config, or no component, and invents none', async () => {
    const fake = fakeClient(read(null))
    renderForm(['frame_rate_min_hz'], fake)
    open()
    type(camera.limitLabels.frame_rate_min_hz, '10')
    await save()
    expect(await screen.findByText(camera.refused)).toBeInTheDocument()
    expect(fake.put).not.toHaveBeenCalled()
  })

  it('sends neither a non-finite nor an empty field', async () => {
    const fake = fakeClient()
    renderForm(['brightness_min_pct', 'brightness_max_pct'], fake)
    open()
    type(camera.limitLabels.brightness_min_pct, 'Infinity')
    type(camera.limitLabels.brightness_max_pct, '')
    await save()
    expect(fake.get).not.toHaveBeenCalled()
    expect(fake.put).not.toHaveBeenCalled()

    type(camera.limitLabels.brightness_min_pct, '1e999')
    type(camera.limitLabels.brightness_max_pct, '80')
    await save()
    await screen.findByText(camera.saved)
    const config = fake.put.mock.calls[0][2] as EntityHardwareConfig
    expect(config.component?.limits?.values).toEqual({
      frame_rate_min_hz: 5,
      brightness_max_pct: 80
    })
    expect(Object.keys(config.provenance ?? {})).not.toContain(
      'component.limits.values.brightness_min_pct'
    )
  })

  it('renders a typed value as text, never as markup', () => {
    renderForm(['frame_rate_min_hz'], fakeClient())
    open()
    type(camera.limitLabels.frame_rate_min_hz, '<b>1</b>')
    expect(document.querySelector('b')).toBeNull()
  })
})
