// SOLUSDEV-252 S5: a tool's artifact in the transcript — bytes fetched WITH the
// bearer and shown from a data: URL (an <img>, so nothing inside an SVG can
// run; the markup never touches the DOM), then "File this to…?" into .solus.
// SOLUSDEV-330: data:, not blob: — the renderer CSP's img-src allows data: only.
// Filing is File → a small menu of the writable sections (no prompt line or strip).
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import * as solApi from './solApi'
import { ArtifactCard } from './ArtifactCard'
import type { ChatArtifact } from './solChatStore'

vi.mock('./solApi', () => ({ fetchArtifactBlob: vi.fn(), requestBoardModel: vi.fn() }))
const fetchArtifactBlob = vi.mocked(solApi.fetchArtifactBlob)
const requestBoardModel = vi.mocked(solApi.requestBoardModel)
// The three.js view itself is BoardModelView's own test; here it is a marker.
vi.mock('./BoardModelView', () => ({
  BoardModelView: ({ model }: { model: ArrayBuffer }) => (
    <div data-testid="board-model">{model.byteLength}</div>
  )
}))

const SVG: ChatArtifact = {
  artifactId: 'a1',
  uri: '/api/v1/projects/p1/artifacts/a1/content',
  mediaType: 'image/svg+xml',
  title: 'Power tree',
  sourceTool: 'solus.make_diagram',
  summary: 'Battery → regulators → loads',
  filedTo: null
}

beforeEach(() => {
  vi.clearAllMocks()
  fetchArtifactBlob.mockResolvedValue(
    new Blob(['<svg xmlns="http://www.w3.org/2000/svg"><script>1</script></svg>'], {
      type: 'image/svg+xml'
    })
  )
})
describe('ArtifactCard', () => {
  it('fetches an image through the API client and shows it from a data: URL the CSP allows', async () => {
    render(<ArtifactCard projectId="p1" artifact={SVG} onFile={vi.fn()} />)
    const img = await screen.findByRole('img', { name: 'Power tree' })
    expect(img.getAttribute('src')).toMatch(/^data:image\/svg\+xml;base64,/)
    expect(fetchArtifactBlob).toHaveBeenCalledWith('p1', 'a1')
    // The SVG text is image bytes, never markup in the document.
    expect(document.querySelector('svg')).toBeNull()
    expect(document.querySelector('script')).toBeNull()
  })

  it('labels untyped bytes with the artifact media type so the image still decodes', async () => {
    fetchArtifactBlob.mockResolvedValue(new Blob([new Uint8Array([0x89, 0x50, 0x4e, 0x47])]))
    render(
      <ArtifactCard
        projectId="p1"
        artifact={{ ...SVG, mediaType: 'image/png', title: 'Board' }}
        onFile={vi.fn()}
      />
    )
    const img = await screen.findByRole('img', { name: 'Board' })
    expect(img.getAttribute('src')).toBe('data:image/png;base64,iVBORw==')
  })

  it('renders other media as a file chip without fetching the bytes', () => {
    render(
      <ArtifactCard
        projectId="p1"
        artifact={{ ...SVG, mediaType: 'application/zip', title: 'kicad-export.zip' }}
        onFile={vi.fn()}
      />
    )
    expect(screen.getByText('kicad-export.zip')).toBeInTheDocument()
    expect(screen.getByText('application/zip')).toBeInTheDocument()
    expect(fetchArtifactBlob).not.toHaveBeenCalled()
    expect(screen.queryByRole('img')).toBeNull()
  })

  it('says so when the bytes cannot be fetched — never a broken image', async () => {
    fetchArtifactBlob.mockRejectedValue(new Error('gone'))
    render(<ArtifactCard projectId="p1" artifact={SVG} onFile={vi.fn()} />)
    expect(await screen.findByText(/couldn’t load/i)).toBeInTheDocument()
    expect(screen.queryByRole('img')).toBeNull()
  })

  it('offers File and Keep in chat only — no prompt line and no section strip', () => {
    render(<ArtifactCard projectId="p1" artifact={SVG} onFile={vi.fn()} />)
    expect(screen.queryByText(/file this to/i)).toBeNull()
    expect(screen.queryByRole('radiogroup')).toBeNull()
    expect(screen.queryByRole('menu')).toBeNull()
    expect(screen.getByRole('button', { name: 'File' })).toHaveAttribute('aria-haspopup', 'menu')
    expect(screen.getByRole('button', { name: 'Keep in chat' })).toBeInTheDocument()
  })

  it('File opens a menu of the writable sections, each saying what it holds', () => {
    render(<ArtifactCard projectId="p1" artifact={SVG} onFile={vi.fn()} />)
    fireEvent.click(screen.getByRole('button', { name: 'File' }))
    const items = screen.getAllByRole('menuitem')
    expect(items.map((i) => i.querySelector('.sol-file-name')?.textContent)).toEqual([
      'Goals',
      'Constraints',
      'Documentation',
      'Error logging',
      'Environment'
    ])
    // Members and History are views SOL fills itself; nothing can be filed there.
    expect(screen.queryByRole('menuitem', { name: /members|history/i })).toBeNull()
    expect(items[1]).toHaveTextContent(/rules, compliance, style and budgets/i)
    expect(screen.getByRole('button', { name: 'File' })).toHaveAttribute('aria-expanded', 'true')
    expect(items[0]).toHaveFocus()
  })

  it('picking a section files there at once and closes the menu', async () => {
    const onFile = vi.fn(async () => undefined)
    const { rerender } = render(<ArtifactCard projectId="p1" artifact={SVG} onFile={onFile} />)
    fireEvent.click(screen.getByRole('button', { name: 'File' }))
    fireEvent.click(screen.getByRole('menuitem', { name: /environment/i }))
    await waitFor(() => expect(onFile).toHaveBeenCalledWith('environment'))
    expect(screen.queryByRole('menu')).toBeNull()
    // The host marks the store item filed; the card renders that, not local state.
    rerender(
      <ArtifactCard projectId="p1" artifact={{ ...SVG, filedTo: 'environment' }} onFile={onFile} />
    )
    expect(screen.getByText('Filed to Environment')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'File' })).toBeNull()
  })

  it('arrow keys move through the menu; Escape closes it and returns focus to File', () => {
    render(<ArtifactCard projectId="p1" artifact={SVG} onFile={vi.fn()} />)
    const file = screen.getByRole('button', { name: 'File' })
    fireEvent.click(file)
    const items = screen.getAllByRole('menuitem')
    fireEvent.keyDown(items[0], { key: 'ArrowDown' })
    expect(items[1]).toHaveFocus()
    fireEvent.keyDown(items[1], { key: 'ArrowUp' })
    fireEvent.keyDown(items[0], { key: 'ArrowUp' })
    expect(items[4]).toHaveFocus() // wraps
    fireEvent.keyDown(items[4], { key: 'Escape' })
    expect(screen.queryByRole('menu')).toBeNull()
    expect(file).toHaveFocus()
  })

  it('a click outside closes the menu without filing', () => {
    const onFile = vi.fn()
    render(<ArtifactCard projectId="p1" artifact={SVG} onFile={onFile} />)
    fireEvent.click(screen.getByRole('button', { name: 'File' }))
    fireEvent.mouseDown(document.body)
    expect(screen.queryByRole('menu')).toBeNull()
    expect(onFile).not.toHaveBeenCalled()
  })

  it('shows the API error inline and keeps the row live when filing fails', async () => {
    const onFile = vi.fn(async () => {
      throw new Error('That artifact has expired.')
    })
    render(<ArtifactCard projectId="p1" artifact={SVG} onFile={onFile} />)
    fireEvent.click(screen.getByRole('button', { name: 'File' }))
    fireEvent.click(screen.getByRole('menuitem', { name: /documentation/i }))
    expect(await screen.findByText('That artifact has expired.')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'File' })).toBeEnabled()
  })

  it('"Keep in chat" hides the filing row and leaves the artifact', async () => {
    render(<ArtifactCard projectId="p1" artifact={SVG} onFile={vi.fn()} />)
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: 'Keep in chat' }))
    })
    expect(screen.queryByRole('button', { name: 'File' })).toBeNull()
    expect(screen.queryByRole('radiogroup')).toBeNull()
    expect(await screen.findByRole('img', { name: 'Power tree' })).toBeInTheDocument()
  })

  it('clicking a picture opens a pan-and-zoom view; Escape closes it and refocuses the picture', async () => {
    render(<ArtifactCard projectId="p1" artifact={SVG} onFile={vi.fn()} />)
    const open = await screen.findByRole('button', { name: 'Enlarge Power tree' })
    fireEvent.click(open)
    const dialog = screen.getByRole('dialog', { name: 'Power tree' })
    expect(dialog).toContainElement(screen.getAllByRole('img', { name: 'Power tree' })[1])
    expect(requestBoardModel).not.toHaveBeenCalled()
    fireEvent.keyDown(dialog, { key: 'Escape' })
    expect(screen.queryByRole('dialog')).toBeNull()
    expect(open).toHaveFocus()
  })

  it('a 3D board render opens the orbit viewer on the model its companion exports', async () => {
    const board = { ...SVG, mediaType: 'image/png', title: 'camera-adapter', modelEntityId: 'e1' }
    const glb = new Uint8Array(24).fill(0x20)
    const view = new DataView(glb.buffer)
    glb.set(new TextEncoder().encode('glTF'))
    view.setUint32(4, 2, true)
    view.setUint32(8, 24, true)
    view.setUint32(12, 4, true) // a 4-byte JSON chunk: {}
    view.setUint32(16, 0x4e4f534a, true)
    glb.set(new TextEncoder().encode('{}'), 20)
    requestBoardModel.mockResolvedValue({ artifactId: 'm1' })
    fetchArtifactBlob.mockImplementation(async (_p, id) =>
      id === 'm1' ? new Blob([glb]) : new Blob([new Uint8Array([1])], { type: 'image/png' })
    )
    render(<ArtifactCard projectId="p1" artifact={board} onFile={vi.fn()} />)
    fireEvent.click(await screen.findByRole('button', { name: 'Open camera-adapter in 3D' }))
    expect(screen.getByRole('dialog', { name: 'camera-adapter' })).toHaveTextContent(
      /exporting the board/i
    )
    expect(await screen.findByTestId('board-model')).toHaveTextContent('24')
    expect(requestBoardModel).toHaveBeenCalledWith('p1', 'e1')
  })

  it('says why when the board model cannot be had', async () => {
    const board = { ...SVG, mediaType: 'image/png', title: 'camera-adapter', modelEntityId: 'e1' }
    requestBoardModel.mockRejectedValue(new Error('No 3D model right now: no companion'))
    render(<ArtifactCard projectId="p1" artifact={board} onFile={vi.fn()} />)
    fireEvent.click(await screen.findByRole('button', { name: 'Open camera-adapter in 3D' }))
    expect(await screen.findByText('No 3D model right now: no companion')).toBeInTheDocument()
    expect(screen.queryByTestId('board-model')).toBeNull()
  })

  it('renders an untrusted title as text, never markup', () => {
    render(
      <ArtifactCard
        projectId="p1"
        artifact={{ ...SVG, mediaType: 'text/plain', title: '<b onclick=x>hi</b>' }}
        onFile={vi.fn()}
      />
    )
    expect(screen.getByText('<b onclick=x>hi</b>')).toBeInTheDocument()
    expect(document.querySelector('b')).toBeNull()
  })
})
