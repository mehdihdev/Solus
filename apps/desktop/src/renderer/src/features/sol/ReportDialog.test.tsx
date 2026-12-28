// SOLUSDEV-341: the pop-up from the first step to the opened PDF. pdf.js is stood in for; the
// real one is exercised in the running app.
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { ApiError } from '../../lib/api/envelope.types'
import * as designReport from './designReport'
import type { DesignReportInput } from './designReport'
import * as pdfDocument from './pdfDocument'
import { ReportDialog } from './ReportDialog'
import * as solApi from './solApi'
import { resetSolChatSessions, selectSession, useSolChatStore } from './solChatStore'
import { useSolSessionStore } from './solSessionStore'

vi.mock('./pdfDocument', () => ({ openPdf: vi.fn() }))
vi.mock('./solApi', async (original) => ({
  ...(await original<typeof solApi>()),
  createSolConversation: vi.fn(),
  deleteSolConversation: vi.fn(),
  fetchArtifactBlob: vi.fn()
}))
vi.mock('./designReport', async (original) => ({
  ...(await original<typeof designReport>()),
  streamDesignReport: vi.fn()
}))

const ARTIFACT = {
  artifactId: 'a1',
  uri: '/x',
  mediaType: 'application/pdf',
  title: 'bme280 design report',
  sourceTool: 'design_report',
  summary: 'PDF, 2 sheets.'
}
const stream = vi.mocked(designReport.streamDesignReport)
const draw = vi.fn<(...args: unknown[]) => () => void>(() => () => undefined)
const close = vi.fn()
const documents = { save: vi.fn(), print: vi.fn() }

/** Holds the stream open; the test sends its events and ends it. */
function held(): { input: () => DesignReportInput; end: () => void } {
  let end = (): void => undefined
  stream.mockImplementation(() => new Promise((resolve) => (end = () => resolve())))
  return { input: () => stream.mock.calls.at(-1)![0], end: () => end() }
}

beforeEach(() => {
  vi.clearAllMocks()
  resetSolChatSessions()
  useSolSessionStore.setState({ conversationByProject: {} })
  vi.mocked(solApi.createSolConversation).mockResolvedValue({ id: 'c1' } as never)
  vi.mocked(solApi.deleteSolConversation).mockResolvedValue(undefined)
  vi.mocked(solApi.fetchArtifactBlob).mockResolvedValue(new Blob(['%PDF-1.7']))
  vi.mocked(pdfDocument.openPdf).mockResolvedValue({
    pages: [
      { width: 792, height: 612 },
      { width: 792, height: 612 }
    ],
    draw,
    close
  })
  vi.stubGlobal('solus', { documents })
  const nothing = vi.fn()
  vi.stubGlobal('IntersectionObserver', function (seen: (e: object[]) => void) {
    return { observe: () => seen([{ isIntersecting: true }]), disconnect: nothing }
  })
  vi.stubGlobal('ResizeObserver', function () {
    return { observe: nothing, disconnect: nothing }
  })
})
afterEach(() => vi.unstubAllGlobals())

async function opened(): Promise<void> {
  stream.mockImplementation(async ({ onEvent }) => onEvent({ type: 'report', artifact: ARTIFACT }))
  render(<ReportDialog projectId="p1" onClose={vi.fn()} />)
  await screen.findByRole('button', { name: 'Save' })
}

describe('ReportDialog', () => {
  it('shows each step, then the PDF, and leaves its card in the chat', async () => {
    const { input, end } = held()
    render(<ReportDialog projectId="p1" onClose={vi.fn()} />)
    await waitFor(() => expect(stream).toHaveBeenCalledOnce())
    expect(input()).toMatchObject({ projectId: 'p1', conversationId: 'c1' })
    act(() => input().onEvent({ type: 'progress', step: 3, steps: 8, label: 'Simulating' }))
    expect(screen.getByRole('status')).toHaveTextContent('Simulating…')
    expect(screen.getByRole('progressbar')).toHaveAttribute('value', '3')

    act(() => input().onEvent({ type: 'report', artifact: ARTIFACT }))
    end()
    expect(await screen.findByRole('button', { name: 'Go to page 2' })).toBeInTheDocument()
    expect(screen.getByRole('status')).toHaveTextContent('2 pages')
    expect(screen.getAllByRole('img', { name: 'Page 1 of 2' })).toHaveLength(2)
    const { items } = selectSession(useSolChatStore.getState(), 'p1')
    expect(items.map((i) => [i.role, i.content, i.artifacts?.length])).toEqual([
      ['user', '/report', 0],
      ['assistant', 'bme280 design report.', 1]
    ])
  })

  it('asks which design, and makes the one picked', async () => {
    const designs = [
      { name: 'arm', path: 'arm/arm.kicad_pro', openInKicad: true },
      { name: 'base', path: 'base/base.kicad_pro', openInKicad: false }
    ]
    stream.mockImplementation(async ({ onEvent }) => onEvent({ type: 'designs', designs }))
    render(<ReportDialog projectId="p1" onClose={vi.fn()} />)
    expect(await screen.findByText(/open in KiCad/)).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: /base/ }))
    await waitFor(() => expect(stream).toHaveBeenCalledTimes(2))
    expect(stream.mock.calls[1][0].projectPath).toBe('base/base.kicad_pro')
  })

  it('cancels the work when it is closed', async () => {
    const { input } = held()
    const { unmount } = render(<ReportDialog projectId="p1" onClose={vi.fn()} />)
    await waitFor(() => expect(stream).toHaveBeenCalledOnce())
    const { signal, onEvent } = input()
    unmount()
    expect(signal?.aborted).toBe(true)
    onEvent({ type: 'report', artifact: ARTIFACT })
    expect(selectSession(useSolChatStore.getState(), 'p1').items).toEqual([])
  })

  it('says why it failed and can try again', async () => {
    stream.mockRejectedValueOnce(new ApiError(409, 'companion_offline', 'Open the folder.'))
    render(<ReportDialog projectId="p1" onClose={vi.fn()} />)
    expect(await screen.findByRole('alert')).toHaveTextContent('Open the folder.')
    stream.mockResolvedValueOnce(undefined)
    fireEvent.click(screen.getByRole('button', { name: 'Try again' }))
    // A stream that ends with nothing is a failure too, never an endless wait.
    expect(await screen.findByRole('alert')).toHaveTextContent('could not be made')
  })

  it('tells a viewer that they cannot make one', async () => {
    const refused = new ApiError(403, 'forbidden', 'no')
    vi.mocked(solApi.createSolConversation).mockRejectedValue(refused)
    render(<ReportDialog projectId="p1" onClose={vi.fn()} />)
    expect(await screen.findByRole('alert')).toHaveTextContent('not make reports')
    expect(stream).not.toHaveBeenCalled()
  })

  it('leaves no empty chat behind when no report was made', async () => {
    held()
    const { unmount } = render(<ReportDialog projectId="p1" onClose={vi.fn()} />)
    await waitFor(() => expect(stream).toHaveBeenCalledOnce())
    unmount()
    expect(solApi.deleteSolConversation).toHaveBeenCalledWith('p1', 'c1')
    expect(useSolSessionStore.getState().conversationByProject).toEqual({})
  })

  it('never removes a chat that was there before, or one that has the report', async () => {
    useSolSessionStore.setState({ conversationByProject: { p1: 'old' } })
    held()
    const first = render(<ReportDialog projectId="p1" onClose={vi.fn()} />)
    await waitFor(() => expect(stream).toHaveBeenCalledOnce())
    first.unmount()
    useSolSessionStore.setState({ conversationByProject: {} })
    stream.mockImplementation(async ({ onEvent }) =>
      onEvent({ type: 'report', artifact: ARTIFACT })
    )
    const second = render(<ReportDialog projectId="p1" onClose={vi.fn()} />)
    await screen.findByRole('button', { name: 'Save' })
    second.unmount()
    expect(solApi.deleteSolConversation).not.toHaveBeenCalled()
  })

  it('closes on Escape wherever the focus is, keeps Tab inside, and gives the focus back', async () => {
    const opener = document.body.appendChild(document.createElement('button'))
    opener.focus()
    const onClose = vi.fn()
    held()
    const { unmount } = render(<ReportDialog projectId="p1" onClose={onClose} />)
    const button = screen.getByRole('button', { name: 'Close' })
    expect(button).toHaveFocus()
    fireEvent.keyDown(button, { key: 'Tab' })
    expect(button).toHaveFocus()
    button.blur()
    fireEvent.keyDown(document.body, { key: 'Tab' })
    expect(button).toHaveFocus()
    button.blur()
    fireEvent.keyDown(document.body, { key: 'Escape' })
    expect(onClose).toHaveBeenCalledOnce()
    unmount()
    expect(opener).toHaveFocus()
    opener.remove()
  })

  it('saves and prints the very bytes it was given, and says how that went', async () => {
    await opened()
    documents.save.mockResolvedValue({ ok: true })
    fireEvent.click(screen.getByRole('button', { name: 'Save' }))
    await waitFor(() => expect(screen.getByRole('status')).toHaveTextContent('Saved.'))
    const [title, bytes] = documents.save.mock.calls[0]
    expect([title, new TextDecoder().decode(bytes)]).toEqual([ARTIFACT.title, '%PDF-1.7'])

    documents.print.mockResolvedValue({ ok: false, reason: 'cancelled' })
    fireEvent.click(screen.getByRole('button', { name: 'Print' }))
    await waitFor(() => expect(screen.getByRole('status')).toHaveTextContent('2 pages'))
    documents.print.mockResolvedValue({ ok: false, reason: 'failed' })
    await waitFor(() => expect(screen.getByRole('button', { name: 'Print' })).toBeEnabled())
    fireEvent.click(screen.getByRole('button', { name: 'Print' }))
    await waitFor(() => expect(screen.getByRole('status')).toHaveTextContent('not be printed'))
  })

  it('zooms the pages and not the thumbnails', async () => {
    await opened()
    fireEvent.click(screen.getByRole('button', { name: 'Zoom in' }))
    expect(screen.getByText('150%')).toBeInTheDocument()
    const [thumb, page] = screen.getAllByRole('img', { name: 'Page 1 of 2' })
    expect([thumb.style.width, page.style.width]).toEqual(['104px', '360px'])
  })

  it('marks a page that cannot be drawn instead of leaving it white', async () => {
    draw.mockImplementationOnce((...args: unknown[]) => {
      ;(args[3] as () => void)()
      return () => undefined
    })
    await opened()
    expect(screen.getByRole('img', { name: /could not be drawn/ })).toHaveAttribute('data-failed')
  })

  it('says so when the PDF cannot be opened', async () => {
    vi.mocked(pdfDocument.openPdf).mockRejectedValue(new Error('bad'))
    stream.mockImplementation(async ({ onEvent }) =>
      onEvent({ type: 'report', artifact: ARTIFACT })
    )
    render(<ReportDialog projectId="p1" onClose={vi.fn()} />)
    expect(await screen.findByText('This PDF could not be opened.')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Save' })).toBeNull()
  })

  it('says an unfiled report is gone after its 60 days, and how to get it back', async () => {
    vi.mocked(solApi.fetchArtifactBlob).mockRejectedValue(new ApiError(404, 'not_found', 'gone'))
    stream.mockImplementation(async ({ onEvent }) =>
      onEvent({ type: 'report', artifact: ARTIFACT })
    )
    render(<ReportDialog projectId="p1" onClose={vi.fn()} />)
    expect(await screen.findByText(/no longer stored.*\/report/)).toBeInTheDocument()
  })
})
