// SOLUSDEV-235 / EXT-16 — what Live Bench adds AROUND the canvas: the header
// status line (honest about unknown vs. nothing streaming), the connected
// source kinds handed to the picker, and Store navigation. The canvas itself
// is mocked here; features/canvas carries its own tests.
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import type { Focus, SourceKind } from '@solus/shared-types'
import { OFFLINE_NOTE, type WidgetCanvasProps } from '../../canvas'
import type { BenchSession, Source } from '../../../lib/api/resources'
import { api } from '../../../lib/api/client'
import {
  getWidgetLayout,
  listProjectExtensions,
  putWidgetLayout,
  type WidgetLayoutApi,
  type WidgetLayoutSlotApi
} from '../../../lib/api/resources.extensions'
import type { ProjectSourcesData } from '../../project/useProjectSources'
import { fakeManifest } from '../../extensions/frame/testing/fixtures'
import {
  useDevExtensionsStore,
  type DevExtensionEntry
} from '../../devExtensions/devExtensionsStore'
import { BenchCanvasHost } from './BenchCanvasHost'

// The first two describes mock the canvas; the re-homed canvas cases (SOLUSDEV-330 P2, moved
// from the old Live Bench screen test) switch the real one in.
const canvasMode = vi.hoisted(() => ({ real: false }))
vi.mock('../../canvas', async (importOriginal) => {
  const real = await importOriginal<typeof import('../../canvas')>()
  return {
    ...real,
    WidgetCanvas: (props: WidgetCanvasProps) =>
      canvasMode.real ? (
        <real.WidgetCanvas {...props} />
      ) : (
        <div data-testid="canvas-mock" data-project={props.projectId}>
          {props.header}
          <span data-testid="kinds">
            {props.connectedKinds === null || props.connectedKinds === undefined
              ? 'unknown'
              : [...props.connectedKinds].sort().join(',')}
          </span>
          {props.onOpenStore && (
            <button type="button" onClick={props.onOpenStore}>
              open store
            </button>
          )}
          <span data-testid="dev">
            {(props.dev ?? [])
              .map((d) => `${d.ref}|${d.name}|${d.path}|${d.size.preferred}`)
              .join(';')}
          </span>
        </div>
      )
  }
})

vi.mock('../../../lib/api/client', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../../lib/api/client')>()),
  api: { request: vi.fn(), requestPage: vi.fn() }
}))

// The canvas's own client calls (layout GET/PUT, install snapshot), mocked at the resource seam.
vi.mock('../../../lib/api/resources.extensions', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../../lib/api/resources.extensions')>()),
  getWidgetLayout: vi.fn(),
  putWidgetLayout: vi.fn(),
  listProjectExtensions: vi.fn()
}))

const sourcesMock = vi.hoisted(() => vi.fn())
vi.mock('../../project/useProjectSources', () => ({ useProjectSources: sourcesMock }))

const FOCUS: Focus = {
  entity: { projectId: 'p1', entityId: 'e1' },
  domain: 'mechanical',
  label: 'elbow motor',
  path: []
}

const SESSION = { id: 's1', device_ids: [] } as unknown as BenchSession

function devEntry(
  slug: string,
  views: ReturnType<typeof fakeManifest>['views'] = {
    widget: { entry: 'w.html', preferred: 'wide', minimum: 'standard' }
  }
): DevExtensionEntry {
  return {
    manifest: fakeManifest({
      extension: { ...fakeManifest().extension, id: slug, name: slug.toUpperCase() },
      views
    }),
    devPath: `/code/${slug}`,
    loadedAt: '2026-09-05T00:00:00Z',
    acknowledged: true,
    problems: []
  }
}

function sources(status: ProjectSourcesData['status'], types: string[] = []): void {
  sourcesMock.mockReturnValue({
    status,
    sources: types.map((type, i) => ({ id: `s${i}`, type }) as unknown as Source),
    actions: { refresh: vi.fn(), syncNow: vi.fn(), disconnect: vi.fn() }
  })
}

function mount(
  overrides: Partial<Parameters<typeof BenchCanvasHost>[0]> = {}
): ReturnType<typeof vi.fn> {
  const onNavigate = vi.fn()
  render(
    <BenchCanvasHost
      projectId="p1"
      focus={null}
      onFocusChange={vi.fn()}
      sessions={null}
      onNavigate={onNavigate}
      {...overrides}
    />
  )
  return onNavigate
}

describe('BenchCanvasHost', () => {
  it('puts the title and the focused part into the canvas header', () => {
    sources('ready')
    mount({ focus: FOCUS })
    const canvas = screen.getByTestId('canvas-mock')
    expect(canvas).toHaveAttribute('data-project', 'p1')
    expect(screen.getByRole('heading', { name: 'Live Bench' })).toBeInTheDocument()
    expect(screen.getByText('FOCUSED')).toBeInTheDocument()
    expect(screen.getByText('elbow motor')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Add hardware' })).toBeNull()
  })

  it('stays focused even while sessions report streaming devices', () => {
    sources('ready')
    mount({ focus: FOCUS, sessions: [SESSION] })
    expect(screen.getByText('FOCUSED')).toBeInTheDocument()
    expect(screen.queryByText('NOTHING STREAMING')).toBeNull()
  })

  it('offers Add hardware only once the inventory is confirmed empty', () => {
    sources('ready')
    const onNavigate = mount({ sessions: [] })
    expect(screen.getByText('NOTHING STREAMING')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Add hardware' }))
    expect(onNavigate).toHaveBeenCalledWith('workspace')
  })

  it('says only that no part is focused while sessions are unknown', () => {
    sources('ready')
    mount({ sessions: null })
    expect(screen.getByText('NO PART FOCUSED')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Add hardware' })).toBeNull()
  })

  it('hands the picker the connected source KINDS (github → code, kicad → eda), unknown types dropped', () => {
    sources('ready', ['github', 'kicad', 'not-a-kind'])
    mount()
    const kinds = screen.getByTestId('kinds').textContent?.split(',') as SourceKind[]
    expect(kinds).toEqual(['code', 'eda'])
  })

  it('reports kinds as unknown (every requirement unmet) when the sources list is offline', () => {
    sources('offline', ['github'])
    mount()
    expect(screen.getByTestId('kinds')).toHaveTextContent('unknown')
  })

  it('routes the picker’s Store link through shell navigation', () => {
    sources('ready')
    const onNavigate = mount()
    fireEvent.click(screen.getByRole('button', { name: 'open store' }))
    expect(onNavigate).toHaveBeenCalledWith('store')
  })
})

describe('BenchCanvasHost — developer registrations (EXT-20)', () => {
  beforeEach(() => useDevExtensionsStore.getState().reset())

  it('lists only validated registrations with a widget view, as picker rows', () => {
    sources('ready')
    useDevExtensionsStore.setState({
      entries: {
        lab: devEntry('lab'),
        'page-only': devEntry('page-only', {
          page: { entry: 'p.html', icon: 'i.svg', label: 'Page' }
        }),
        broken: {
          manifest: null,
          devPath: '/code/broken',
          loadedAt: 'x',
          acknowledged: true,
          problems: ['nope']
        }
      }
    })
    mount()
    expect(screen.getByTestId('dev')).toHaveTextContent('ext:lab|LAB|/code/lab|wide')
    expect(screen.getByTestId('dev').textContent?.split(';')).toHaveLength(1)
  })

  it('hands the canvas the session’s dev widgets and drops them when the registration goes', () => {
    sources('ready')
    useDevExtensionsStore.setState({ entries: { lab: devEntry('lab') } })
    mount()
    expect(screen.getByTestId('dev')).toHaveTextContent('ext:lab|LAB|/code/lab|wide')
    act(() => useDevExtensionsStore.setState({ entries: {} }))
    expect(screen.getByTestId('dev')).toHaveTextContent('')
  })
})

// SOLUSDEV-330 P2: re-homed from the old Live Bench screen test (the canvas moved to the
// Workspace's widgets view); the real canvas, scripted at the layout resource seam.
const DEFAULT_SLOT: WidgetLayoutSlotApi = { ref: 'builtin:livebench', size: 'wide' }

function layoutApi(layout: WidgetLayoutSlotApi[], updatedAt: string | null): WidgetLayoutApi {
  return { project_id: 'p1', layout, updated_at: updatedAt }
}

/** A never-arranged project (server default) or a stored layout; no installs; PUT echoes. */
function routeCanvas(stored: WidgetLayoutSlotApi[] | null = null): void {
  vi.mocked(getWidgetLayout).mockImplementation(async () =>
    stored === null ? layoutApi([], null) : layoutApi(stored, '2026-08-16T00:00:00Z')
  )
  vi.mocked(putWidgetLayout).mockImplementation(async (_p, layout) => layoutApi([...layout], 'now'))
  vi.mocked(listProjectExtensions).mockResolvedValue({
    data: [],
    meta: { has_next: false, next_cursor: null }
  } as never)
}

const slots = (): HTMLElement[] => screen.queryAllByTestId('widget-slot')
const addWidgetButtons = (): HTMLElement[] =>
  screen.queryAllByRole('button', { name: /add widget/i })

describe('BenchCanvasHost — the real canvas (re-homed from the Live Bench screen)', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    canvasMode.real = true
    sources('ready')
    vi.mocked(api.request).mockResolvedValue({ entity_id: 'e1', signals: [] } as never)
    routeCanvas()
  })
  afterEach(() => {
    canvasMode.real = false
  })

  it('shows exactly one Add widget button once the layout loads', async () => {
    mount({ focus: FOCUS })
    await waitFor(() => expect(slots()).toHaveLength(1))
    expect(addWidgetButtons()).toHaveLength(1)
    expect(getWidgetLayout).toHaveBeenCalledWith('p1')
  })

  it('the picker adds a built-in, appends its slot and saves the layout', async () => {
    mount({ focus: FOCUS })
    await waitFor(() => expect(addWidgetButtons()).toHaveLength(1))
    fireEvent.click(addWidgetButtons()[0])
    const dialog = screen.getByRole('dialog', { name: 'Add widget' })
    // The default slot is already on the canvas: it reads Added, not Add.
    expect(within(dialog).getByText('Added')).toBeInTheDocument()
    fireEvent.click(within(dialog).getByRole('button', { name: 'Add Reference' }))
    expect(screen.queryByRole('dialog')).toBeNull()
    expect(slots().map((s) => s.dataset.ref)).toEqual(['builtin:livebench', 'builtin:reference'])
    await waitFor(
      () =>
        expect(putWidgetLayout).toHaveBeenCalledWith('p1', [
          DEFAULT_SLOT,
          { ref: 'builtin:reference', size: 'compact' }
        ]),
      { timeout: 2_000 }
    )
  })

  it('an empty saved layout shows the canvas empty state, still with the header line', async () => {
    routeCanvas([])
    mount({ sessions: [] })
    expect(await screen.findByText('Nothing on your bench.')).toBeInTheDocument()
    expect(slots()).toHaveLength(0)
    expect(screen.getByText('NOTHING STREAMING')).toBeInTheDocument()
  })

  it('a failed layout read renders the default slot with the offline note', async () => {
    vi.mocked(getWidgetLayout).mockRejectedValue(new TypeError('network'))
    mount({ focus: FOCUS })
    expect(await screen.findByRole('button', { name: 'Retry' })).toBeInTheDocument()
    const notes = screen.getAllByRole('status').map((el) => el.textContent ?? '')
    expect(notes.some((text) => text.includes(OFFLINE_NOTE))).toBe(true)
    expect(slots().map((s) => s.dataset.ref)).toEqual(['builtin:livebench'])
  })

  it('the picker’s Browse the Store goes to the Store', async () => {
    const onNavigate = mount({ focus: FOCUS })
    await waitFor(() => expect(addWidgetButtons()).toHaveLength(1))
    fireEvent.click(addWidgetButtons()[0])
    fireEvent.click(screen.getByRole('button', { name: 'Browse the Store' }))
    expect(onNavigate).toHaveBeenCalledWith('store')
  })

  it('the default slot holds the Live Bench widget, scoped to the focused part', async () => {
    mount({ focus: FOCUS })
    await waitFor(() =>
      expect(api.request).toHaveBeenCalledWith('/projects/p1/bench/recent/e1', {
        signal: expect.any(AbortSignal)
      })
    )
    // No telemetry for the part: the widget's own honest empty state.
    expect(
      await screen.findByText(/No telemetry yet for elbow motor in this selection\./)
    ).toBeInTheDocument()
    expect(slots().map((s) => s.dataset.ref)).toEqual(['builtin:livebench'])
    // Nothing was written: an untouched project never accumulates layout rows.
    expect(putWidgetLayout).not.toHaveBeenCalled()
  })
})
