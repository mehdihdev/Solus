// SOLUSDEV-330 P5C review round 1 (findings 7 and 9): the twins and shared prompt follows this
// computer's camera list (a camera that appears is offered, one that goes is dropped), and a
// confirmed port tie shows the video only for the same camera. Fake lists only: no camera.
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import { BENCH_COPY } from '../benchCopy.constants'
import type { CameraPick } from '../media/cameraPicks'
import type { LocalCamera } from '../media/cameraSource'
import type { CameraStreamEntry } from '../media/cameraStreamStore'
import type { CameraTie } from '../media/cameraTie'
import type { CameraStreamState } from '../media/useCameraStream'
import { CameraTieView } from './CameraTieView'

const R1_TWIN = 'Twin (1234:5678)'
const R1_OTHER = 'Other Cam (1111:2222)'
const R1_DESK = 'Desk Cam (046d:0825)'
const R1_PORT = '3-2.1'
const { camera } = BENCH_COPY

const R1_IDLE: CameraStreamState = {
  stream: null,
  phase: 'no_pick',
  link: null,
  fps: null,
  width: null,
  height: null,
  behindMs: null,
  lastFrameAt: null,
  recording: false,
  encoderFailed: false
}

const r1Cams = (...ids: string[]): LocalCamera[] =>
  ids.map((deviceId) => ({ deviceId, label: R1_TWIN }))

function r1Entry(tie: CameraTie, pick: CameraPick | null = null): CameraStreamEntry {
  return { stream: R1_IDLE, pick, choose: vi.fn(), forget: vi.fn(), tie, taken: [] }
}

/** A device-change source the test fires by hand. */
function r1Changes(): { on: (listener: () => void) => () => void; fire: () => void } {
  const listeners = new Set<() => void>()
  return {
    on: (listener) => {
      listeners.add(listener)
      return () => listeners.delete(listener)
    },
    fire: () => listeners.forEach((listener) => listener())
  }
}

const r1Offered = (): string[] =>
  within(screen.getByRole('combobox', { name: camera.pickTitle }))
    .getAllByRole('option')
    .map((option) => (option as HTMLOptionElement).value)

describe('the prompt follows the camera list (finding 9)', () => {
  const twins = (options: string[]): CameraTie => ({ kind: 'twins', port: '1-1', options })

  it('re-reads when the tie offers a camera that appeared, and offers it', async () => {
    let found = r1Cams('d1', 'd2')
    const list = vi.fn(async () => found)
    const changes = r1Changes()
    const view = (tie: CameraTie): React.JSX.Element => (
      <CameraTieView
        entry={r1Entry(tie)}
        stream={R1_IDLE}
        partId="A"
        list={list}
        onDeviceChange={changes.on}
        measures={null}
      />
    )
    const { rerender } = render(view(twins(['d1', 'd2'])))
    await waitFor(() => expect(r1Offered()).toEqual(['d1', 'd2']))
    found = r1Cams('d1', 'd2', 'd3')
    rerender(view(twins(['d1', 'd2', 'd3'])))
    await waitFor(() => expect(r1Offered()).toEqual(['d1', 'd2', 'd3']))
    expect(list.mock.calls.length).toBeGreaterThanOrEqual(2)
    found = r1Cams('d3', 'd4')
    rerender(view(twins(['d3', 'd4'])))
    await waitFor(() => expect(r1Offered()).toEqual(['d3', 'd4']))
    expect(screen.queryByText(camera.noCamera)).toBeNull()
  })

  it('a device change offers a camera that appears and drops one that goes', async () => {
    let found = r1Cams('d1')
    const changes = r1Changes()
    render(
      <CameraTieView
        entry={r1Entry({ kind: 'untied' })}
        stream={R1_IDLE}
        partId="A"
        list={async () => found}
        onDeviceChange={changes.on}
        measures={null}
      />
    )
    await waitFor(() => expect(r1Offered()).toEqual(['d1']))
    found = r1Cams('d1', 'd2')
    act(() => changes.fire())
    await waitFor(() => expect(r1Offered()).toEqual(['d1', 'd2']))
    found = r1Cams('d2')
    act(() => changes.fire())
    await waitFor(() => expect(r1Offered()).toEqual(['d2']))
  })
})

describe('a confirmed port tie needs the same camera (findings 7, 10)', () => {
  it('a pick of the same device id under another label asks again, no video', async () => {
    const tie: CameraTie = { kind: 'atPort', deviceId: 'd3', label: R1_OTHER, port: R1_PORT }
    const entry = r1Entry(tie, { deviceId: 'd3', label: R1_DESK })
    render(<CameraTieView entry={entry} stream={R1_IDLE} partId="A" measures={null} />)
    expect(screen.getByText(camera.atPort(R1_OTHER, R1_PORT))).toBeInTheDocument()
    expect(document.querySelector('video')).toBeNull()
    expect(screen.queryByText(camera.tiedByPort(R1_PORT))).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: camera.pickButton }))
    expect(entry.choose).toHaveBeenCalledWith({ deviceId: 'd3', label: R1_OTHER })
  })
})
