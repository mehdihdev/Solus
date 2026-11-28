// SOLUSDEV-330 P8-21: the joint zero form on a bound twin body (docs/schemas/hardware-config.md
// "Joint zero"; amendment A2). It opens on `Joint zero`, reads the part's config, and writes
// `twin_zero` and `twin_direction` with `user` provenance and If-Match through onboarding's config
// route; a value past the bounds is refused before any request, a 412 re-reads and asks again, a
// calibration its repo owns is not written, and Clear removes only the two keys.
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, describe, expect, it, vi, type Mock } from 'vitest'
import { ApiError } from '../../../lib/api/envelope.types'
import type { EntityHardwareConfig, EntityHardwareConfigOut } from '../../../lib/api/hardware'
import type { MeasureLimitClient } from '../windows/MeasureLimitForm'
import type { JointKind, Twin, TwinBinding } from './twin.types'
import { TWIN_COPY } from './twinCopy.constants'
import { TwinZeroForm } from './TwinZeroForm'

const PROJECT = 'p1'
const PART = '00000000-0000-4000-8000-000000000041'
const ELBOW = '00000000-0000-4000-8000-000000000111'
const JOINT = '00000000-0000-4000-8000-000000000005'
const { zero } = TWIN_COPY

const BINDING: TwinBinding = {
  partId: PART,
  cadNodeId: ELBOW,
  jointId: JOINT,
  channel: 'elbow.position',
  zero: 0,
  direction: 1,
  zeroState: 'not_confirmed',
  lower: null,
  upper: null,
  status: 'bound',
  reason: null
}
const twinOf = (kind: JointKind): Twin =>
  ({
    bodies: [{ cadNodeId: ELBOW, name: 'elbow' }],
    joints: [{ id: JOINT, kind }],
    bindings: [BINDING]
  }) as unknown as Twin
const config = (calibration: unknown = null): EntityHardwareConfig =>
  ({
    schema_version: 2,
    entity_id: PART,
    component: { lifecycle: 'planned', telemetry: [], calibration },
    provenance: { 'component.telemetry': { by: 'user' } }
  }) as EntityHardwareConfig
const out = (doc: EntityHardwareConfig | null, version = 7): EntityHardwareConfigOut => ({
  entry_id: 'e1',
  entity_id: PART,
  version,
  config: doc
})

interface TzfFake {
  get: Mock<() => Promise<EntityHardwareConfigOut>>
  put: Mock<MeasureLimitClient['put']>
  client: MeasureLimitClient
}

function fake(reads: EntityHardwareConfigOut[], putErrors: unknown[] = []): TzfFake {
  const get = vi.fn(async () => reads[Math.min(get.mock.calls.length - 1, reads.length - 1)]!)
  const put = vi.fn<MeasureLimitClient['put']>(async () => {
    const error = putErrors[put.mock.calls.length - 1]
    if (error !== undefined) throw error
    return reads[0]!
  })
  return { get, put, client: { get, put } as unknown as MeasureLimitClient }
}

async function open(
  client: MeasureLimitClient,
  extra: { kind?: JointKind; binding?: TwinBinding; onChanged?: () => void } = {}
): Promise<void> {
  const { kind = 'revolute', binding = BINDING, onChanged } = extra
  render(
    <TwinZeroForm
      projectId={PROJECT}
      twin={twinOf(kind)}
      binding={binding}
      onChanged={onChanged}
      client={client}
    />
  )
  fireEvent.click(screen.getByRole('button', { name: zero.title }))
  await act(async () => undefined)
}

const save = async (): Promise<void> => {
  fireEvent.click(screen.getByRole('button', { name: zero.save }))
  await act(async () => undefined)
}

afterEach(cleanup)

describe('TwinZeroForm: what it shows', () => {
  it('opens on a bound body with its line, its field and the unit of a revolute joint', async () => {
    const { client, get } = fake([out(config())])
    await open(client)
    expect(get).toHaveBeenCalledWith(PROJECT, PART)
    expect(screen.getByText(zero.line)).toBeInTheDocument()
    expect(screen.getByLabelText(zero.title)).toHaveValue('')
    expect(screen.getByText(zero.unitDeg)).toBeInTheDocument()
    expect(screen.getByLabelText(zero.reversed)).not.toBeChecked()
    expect(screen.queryByRole('button', { name: zero.clear })).toBeNull()
  })

  it('reads millimetres on a prismatic joint', async () => {
    await open(fake([out(config())]).client, { kind: 'prismatic' })
    expect(screen.getByText(zero.unitMm)).toBeInTheDocument()
  })

  it('shows the zero and the direction already set, and offers Clear', async () => {
    const doc = config({ values: { twin_zero: 15, twin_direction: -1 }, owner: 'solus' })
    await open(fake([out(doc)]).client)
    expect(screen.getByLabelText(zero.title)).toHaveValue('15')
    expect(screen.getByLabelText(zero.reversed)).toBeChecked()
    expect(screen.getByRole('button', { name: zero.clear })).toBeInTheDocument()
  })

  it.each([
    ['a body that is not moved', { ...BINDING, status: 'not_moved', reason: 'two_joints' }],
    ['a binding with no joint', { ...BINDING, jointId: null }],
    ['a joint the twin does not have', { ...BINDING, jointId: ELBOW }]
  ] as const)('draws nothing for %s', (_name, binding) => {
    const { container } = render(
      <TwinZeroForm projectId={PROJECT} twin={twinOf('revolute')} binding={binding} />
    )
    expect(container).toBeEmptyDOMElement()
  })

  it('says a calibration its repo owns, with no Save and no Clear', async () => {
    const doc = config({ values: { twin_zero: 3 }, owner: 'repo' })
    await open(fake([out(doc)]).client)
    expect(screen.getByText(zero.repoOwned)).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: zero.save })).toBeNull()
    expect(screen.queryByRole('button', { name: zero.clear })).toBeNull()
  })

  it('closes again on its button', async () => {
    await open(fake([out(config())]).client)
    fireEvent.click(screen.getByRole('button', { name: zero.title }))
    expect(screen.queryByText(zero.line)).toBeNull()
  })
})

describe('TwinZeroForm: Save and Clear', () => {
  it('refuses a value outside the bounds before any request', async () => {
    const { client, put } = fake([out(config())])
    await open(client)
    fireEvent.change(screen.getByLabelText(zero.title), { target: { value: '400' } })
    await save()
    expect(screen.getByRole('status')).toHaveTextContent(TWIN_COPY.binding.zeroOutOfRange)
    expect(put).not.toHaveBeenCalled()
  })

  it('writes the zero and the direction with user provenance and If-Match, then the twin reads again', async () => {
    const onChanged = vi.fn()
    const { client, put } = fake([out(config(), 7)])
    await open(client, { onChanged })
    fireEvent.change(screen.getByLabelText(zero.title), { target: { value: '12.5' } })
    fireEvent.click(screen.getByLabelText(zero.reversed))
    await save()
    const [projectId, partId, written, version] = put.mock.calls[0] as unknown as [
      string,
      string,
      EntityHardwareConfig,
      number
    ]
    expect([projectId, partId, version]).toEqual([PROJECT, PART, 7])
    expect(written.component?.calibration).toEqual({
      values: { twin_zero: 12.5, twin_direction: -1 },
      owner: 'solus'
    })
    expect(written.provenance).toMatchObject({
      'component.calibration.values.twin_zero': { by: 'user' },
      'component.calibration.values.twin_direction': { by: 'user' },
      'component.telemetry': { by: 'user' }
    })
    expect(onChanged).toHaveBeenCalledTimes(1)
    expect(screen.queryByText(zero.line)).toBeNull()
  })

  it('re-reads on a 412 and asks again, then saves on the new version', async () => {
    const onChanged = vi.fn()
    const conflict = new ApiError(412, 'precondition_failed', 'changed')
    const { client, get, put } = fake([out(config(), 7), out(config(), 8)], [conflict])
    await open(client, { onChanged })
    fireEvent.change(screen.getByLabelText(zero.title), { target: { value: '5' } })
    await save()
    expect(get).toHaveBeenCalledTimes(2)
    expect(screen.getByRole('status')).toHaveTextContent(TWIN_COPY.zero.conflict)
    expect(screen.getByLabelText(zero.title)).toHaveValue('5')
    expect(onChanged).not.toHaveBeenCalled()
    await save()
    expect(put.mock.calls[1]?.[3]).toBe(8)
    await waitFor(() => expect(onChanged).toHaveBeenCalledTimes(1))
  })

  it('says a refused write and keeps the form', async () => {
    const { client } = fake([out(config())], [new ApiError(403, 'forbidden', 'no')])
    await open(client)
    fireEvent.change(screen.getByLabelText(zero.title), { target: { value: '5' } })
    await save()
    expect(screen.getByRole('status')).toHaveTextContent(TWIN_COPY.zero.refused)
    expect(screen.getByText(zero.line)).toBeInTheDocument()
  })
})

describe('TwinZeroForm: a refused read, and Clear', () => {
  it('says a refused read and draws no field', async () => {
    const get = vi.fn(async () => {
      throw new ApiError(404, 'not_found', 'gone')
    })
    await open({ get, put: vi.fn() } as unknown as MeasureLimitClient)
    expect(screen.getByRole('status')).toHaveTextContent(TWIN_COPY.zero.refused)
    expect(screen.queryByLabelText(zero.title)).toBeNull()
  })

  it('clears only the two keys, then the twin reads again', async () => {
    const onChanged = vi.fn()
    const doc = config({ values: { offset: 2, twin_zero: 15, twin_direction: -1 }, owner: 'solus' })
    const { client, put } = fake([out(doc)])
    await open(client, { onChanged })
    fireEvent.click(screen.getByRole('button', { name: zero.clear }))
    await act(async () => undefined)
    const written = put.mock.calls[0]?.[2] as unknown as EntityHardwareConfig
    expect(written.component?.calibration).toEqual({ values: { offset: 2 }, owner: 'solus' })
    expect(onChanged).toHaveBeenCalledTimes(1)
  })
})
