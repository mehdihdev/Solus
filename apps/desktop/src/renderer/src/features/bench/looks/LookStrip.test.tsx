// SOLUSDEV-330 P7-18: a look finding's strip (spec 1.17; live-bench.md §10 "A look's finding"):
// the note read once, its stills (at most 3) drawn on canvases through the injected
// `createImageBitmap` (never an object URL), the model's words as text, and a 404 (a camera hidden
// from the viewer) shows the hidden line and draws nothing.
import { render, screen, waitFor } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { BENCH_COPY } from '../benchCopy.constants'
import * as lookApi from './lookApi'
import type { LookNoteView } from './lookApi'
import { LookStrip, type LookDrawDeps } from './LookStrip'

vi.mock('./lookApi', async (importOriginal) => ({
  ...(await importOriginal<typeof import('./lookApi')>()),
  getLookNote: vi.fn(),
  fetchLookStill: vi.fn()
}))

const COPY = BENCH_COPY.look.finding
const HOSTILE = '<img src=x onerror=alert(1)>'

const stillView = (index: number): LookNoteView['stills'][number] => ({
  artifactId: `a${index}`,
  at: `2026-11-22T10:00:0${index}Z`,
  width: 640,
  height: 360
})

const note = (over: Partial<LookNoteView> = {}): LookNoteView => ({
  findingId: 'f1',
  lookId: 'l1',
  cameraId: 'c1',
  trigger: 'finding',
  at: '2026-11-22T10:00:05Z',
  sees: 'The gripper is open.',
  what: 'Check the gripper servo.',
  stills: [stillView(1), stillView(2), stillView(3)],
  ...over
})

interface FakeDraw {
  deps: LookDrawDeps
  drawImage: ReturnType<typeof vi.fn>
  close: ReturnType<typeof vi.fn>
}

function fakeDraw(): FakeDraw {
  const close = vi.fn()
  const drawImage = vi.fn()
  const deps: LookDrawDeps = {
    createImageBitmap: vi.fn(() => Promise.resolve({ close })),
    context: vi.fn(() => ({ drawImage }))
  }
  return { deps, drawImage, close }
}

beforeEach(() => {
  vi.clearAllMocks()
  vi.mocked(lookApi.fetchLookStill).mockImplementation(() =>
    Promise.resolve(new Uint8Array([0xff, 0xd8, 0xff, 0xd9]).buffer)
  )
})

describe('LookStrip', () => {
  it('reads the note once and draws its stills through the injected createImageBitmap', async () => {
    vi.mocked(lookApi.getLookNote).mockResolvedValue(note())
    const draw = fakeDraw()
    const { container } = render(<LookStrip projectId="p1" findingId="f1" deps={draw.deps} />)
    await waitFor(() => expect(draw.close).toHaveBeenCalledTimes(3))
    expect(lookApi.getLookNote).toHaveBeenCalledExactlyOnceWith('p1', 'f1')
    expect(vi.mocked(lookApi.fetchLookStill).mock.calls).toEqual([
      ['p1', 'f1', 'a1'],
      ['p1', 'f1', 'a2'],
      ['p1', 'f1', 'a3']
    ])
    const made = vi.mocked(draw.deps.createImageBitmap).mock.calls.map(([blob]) => blob)
    expect(made).toHaveLength(3)
    for (const blob of made) {
      expect(blob).toBeInstanceOf(Blob)
      expect(blob.type).toBe('image/jpeg')
      expect(blob.size).toBe(4)
    }
    expect(draw.drawImage).toHaveBeenCalledTimes(3)
    expect(draw.drawImage).toHaveBeenCalledWith({ close: draw.close }, 0, 0, 640, 360)
    const canvases = container.querySelectorAll('canvas')
    expect(canvases).toHaveLength(3)
    expect(canvases[0]).toHaveAttribute('width', '640')
    expect(canvases[0]).toHaveAttribute('height', '360')
    // No URL anywhere in the DOM: no element carries a `src`, an `href` or a `style`.
    expect(container.querySelectorAll('[src], [href], [style], img')).toHaveLength(0)
  })

  it('shows the label, What SOL saw and What to check as text', async () => {
    vi.mocked(lookApi.getLookNote).mockResolvedValue(note({ sees: HOSTILE, stills: [] }))
    const { container } = render(<LookStrip projectId="p1" findingId="f1" deps={fakeDraw().deps} />)
    expect(await screen.findByText(HOSTILE)).toBeInTheDocument()
    expect(screen.getByText(COPY.label)).toBeInTheDocument()
    expect(screen.getByText(COPY.sees)).toBeInTheDocument()
    expect(screen.getByText(COPY.what)).toBeInTheDocument()
    expect(screen.getByText('Check the gripper servo.')).toBeInTheDocument()
    expect(container.querySelector('img, script')).toBeNull()
  })

  it('leaves out What to check when the note has no `what`', async () => {
    vi.mocked(lookApi.getLookNote).mockResolvedValue(note({ what: null, stills: [] }))
    render(<LookStrip projectId="p1" findingId="f1" deps={fakeDraw().deps} />)
    expect(await screen.findByText(COPY.sees)).toBeInTheDocument()
    expect(screen.queryByText(COPY.what)).not.toBeInTheDocument()
  })
})

describe('LookStrip when the look cannot be shown', () => {
  it('a 404 shows the hidden line and draws nothing', async () => {
    vi.mocked(lookApi.getLookNote).mockResolvedValue(null)
    const draw = fakeDraw()
    const { container } = render(<LookStrip projectId="p1" findingId="f1" deps={draw.deps} />)
    expect(await screen.findByText(COPY.hidden)).toBeInTheDocument()
    expect(container.querySelector('canvas')).toBeNull()
    expect(screen.queryByText(COPY.sees)).not.toBeInTheDocument()
    expect(lookApi.fetchLookStill).not.toHaveBeenCalled()
    expect(draw.deps.createImageBitmap).not.toHaveBeenCalled()
  })

  it('any other failure shows no strip and fetches no still', async () => {
    vi.mocked(lookApi.getLookNote).mockRejectedValue(new Error('down'))
    const { container } = render(<LookStrip projectId="p1" findingId="f1" deps={fakeDraw().deps} />)
    await waitFor(() => expect(container).toBeEmptyDOMElement())
    expect(lookApi.fetchLookStill).not.toHaveBeenCalled()
  })

  it('drops a still that fails and still closes a bitmap it could not draw', async () => {
    vi.mocked(lookApi.getLookNote).mockResolvedValue(note())
    vi.mocked(lookApi.fetchLookStill).mockImplementation((_p, _f, id) =>
      id === 'a2'
        ? Promise.reject(new Error('Look not found'))
        : Promise.resolve(new Uint8Array([1]).buffer)
    )
    const draw = fakeDraw()
    vi.mocked(draw.deps.context).mockReturnValue(null)
    const { container } = render(<LookStrip projectId="p1" findingId="f1" deps={draw.deps} />)
    expect(await screen.findByText('The gripper is open.')).toBeInTheDocument()
    await waitFor(() => expect(draw.close).toHaveBeenCalledTimes(2))
    await waitFor(() => expect(container.querySelectorAll('canvas')).toHaveLength(0))
    expect(draw.drawImage).not.toHaveBeenCalled()
  })
})
