// SOLUSDEV-250 (I3) — the dialog's section components on their own: the
// default interpreter is not repeated in the "other interpreters" list, a
// requirement without a specifier is a bare name, and a section staggers its
// entrance by index.
import { act, render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it, vi } from 'vitest'
import { ApiError } from '../../lib/api/envelope.types'
import type { Source } from '../../lib/api/resources'
import {
  EMPTY_CODE_ENVIRONMENT_VIEW,
  type CodeEnvironmentView,
  type CodeProbe
} from '../../lib/api/resources.codeenv'
import { CHECK_VERSIONS_BUSY_NOTE, SECTION_STAGGER_MS } from '../project/codeEnvironment.constants'
import { InterpreterSection, ProposalSection, Section } from './CodeEnvironmentSections'

const PROBE: CodeProbe = {
  python: { path: '/usr/bin/python3', version: '3.12.4' },
  interpreters: [
    { path: '/usr/bin/python3', version: '3.12.4' },
    { path: '/usr/local/bin/python3.11', version: '3.11.9' }
  ],
  venv: null,
  conda: null,
  uv: null
}

describe('InterpreterSection', () => {
  it('lists the default python once, then the others', () => {
    render(<InterpreterSection probe={PROBE} />)
    expect(screen.getAllByText('/usr/bin/python3')).toHaveLength(1)
    expect(screen.getByText('/usr/local/bin/python3.11')).toBeInTheDocument()
  })

  it('says a program the companion did not run has no checked version', () => {
    // SOLUSDEV-326: a program under HOME is reported by path and never started.
    const mine = { path: '/home/me/.local/bin/uv', version: null }
    const python = { path: '/home/me/miniconda3/bin/python3', version: null }
    render(<InterpreterSection probe={{ ...PROBE, interpreters: [python], python, uv: mine }} />)
    expect(screen.getByText('version not checked')).toBeInTheDocument()
    expect(screen.getByText('uv version not checked')).toBeInTheDocument()
    expect(screen.queryByText(/null/)).not.toBeInTheDocument()
  })
})

// SOLUSDEV-326 (T34c): each version says how it is known, and one button checks
// the ones no file answered (docs/api/code-environment.md §2.1, §4).
const HOME_PYTHON = { path: '/home/me/miniconda3/bin/python3', version: null }
const UNCHECKED: CodeProbe = { ...PROBE, python: HOME_PYTHON, interpreters: [HOME_PYTHON] }
const CHECKED: CodeProbe = {
  ...PROBE,
  python: { ...HOME_PYTHON, version: '3.12.7', version_source: 'checked' },
  interpreters: [{ ...HOME_PYTHON, version: '3.12.7', version_source: 'checked' }]
}
const LOCAL: Source = {
  id: 's1',
  project_id: 'p1',
  type: 'local',
  name: 'bench',
  status: 'connected',
  config: { machine_id: 'm1' },
  account_login: null,
  last_synced_at: null,
  last_error: null,
  created_at: '',
  updated_at: ''
}
const answer = (probe: CodeProbe): CodeEnvironmentView => ({
  ...EMPTY_CODE_ENVIRONMENT_VIEW,
  source: LOCAL,
  probe
})

describe('InterpreterSection version hints', () => {
  it('says where each file-derived version came from', () => {
    const brew = { path: '/opt/homebrew/bin/python3', version: '3.13.1', version_source: 'cellar' }
    const probe: CodeProbe = {
      ...PROBE,
      python: brew,
      interpreters: [
        brew,
        { path: '/home/me/a/bin/python', version: '3.12.4', version_source: 'pyvenv.cfg' },
        { path: '/home/me/b/bin/python', version: '3.12', version_source: 'lib' },
        { path: '/home/me/c/bin/python', version: '3.11.9', version_source: 'conda-meta' },
        { path: '/home/me/d/bin/python', version: '3.10.2', version_source: 'checked' }
      ],
      uv: { path: '/home/me/.local/bin/uv', version: '0.4.0', version_source: 'uv-receipt' }
    }
    render(<InterpreterSection probe={probe} />)
    expect(screen.getByText('from Homebrew')).toBeInTheDocument()
    expect(screen.getByText('from pyvenv.cfg')).toBeInTheDocument()
    expect(screen.getByText('from the lib folder (partial)')).toBeInTheDocument()
    expect(screen.getByText('from conda')).toBeInTheDocument()
    expect(screen.getByText('checked')).toBeInTheDocument()
    expect(screen.getByText("uv 0.4.0 · from uv's receipt")).toBeInTheDocument()
  })

  it('gives a system program, or a source it does not know, no hint', () => {
    const odd = { path: '/home/me/x/python', version: '3.9.1', version_source: 'trust me' }
    render(<InterpreterSection probe={{ ...PROBE, interpreters: [odd] }} />)
    expect(screen.queryByText(/from |checked|trust me/)).not.toBeInTheDocument()
  })
})

describe('InterpreterSection Check versions', () => {
  const button = (): HTMLElement | null => screen.queryByRole('button', { name: 'Check versions' })

  it('shows no button when every version is known', () => {
    render(<InterpreterSection probe={PROBE} source={LOCAL} check={vi.fn()} />)
    expect(button()).not.toBeInTheDocument()
  })

  it('shows no button without a folder linked on this machine', () => {
    render(<InterpreterSection probe={UNCHECKED} check={vi.fn()} />)
    expect(button()).not.toBeInTheDocument()
  })

  it('shows one button when a row is unchecked; pressing sends one request and updates the rows', async () => {
    let finish: (view: CodeEnvironmentView) => void = () => undefined
    const check = vi.fn(() => new Promise<CodeEnvironmentView>((resolve) => (finish = resolve)))
    render(<InterpreterSection probe={UNCHECKED} source={LOCAL} check={check} />)
    expect(screen.getAllByRole('button')).toHaveLength(1)

    await userEvent.click(button()!)

    // Pending: the one button is disabled and says so; a second press sends nothing.
    const pending = screen.getByRole('button', { name: 'Checking…' })
    expect(pending).toBeDisabled()
    await userEvent.click(pending)
    expect(check).toHaveBeenCalledTimes(1)
    expect(check).toHaveBeenCalledWith('p1', 'm1')

    await act(async () => finish(answer(CHECKED)))

    expect(screen.getByText('3.12.7')).toBeInTheDocument()
    expect(screen.getByText('checked')).toBeInTheDocument()
    expect(screen.queryByText('version not checked')).not.toBeInTheDocument()
    expect(screen.queryByRole('button')).not.toBeInTheDocument()
  })

  it('keeps the checked answer when the view re-fetches while the check is in flight', async () => {
    let finish: (view: CodeEnvironmentView) => void = () => undefined
    const check = vi.fn(() => new Promise<CodeEnvironmentView>((resolve) => (finish = resolve)))
    const { rerender } = render(
      <InterpreterSection probe={UNCHECKED} source={LOCAL} check={check} />
    )
    await userEvent.click(button()!)

    // The 30 s poll (or a window focus) lands mid-check: a new, equal probe object.
    rerender(<InterpreterSection probe={{ ...UNCHECKED }} source={LOCAL} check={check} />)
    await act(async () => finish(answer(CHECKED)))

    expect(screen.getByText('3.12.7')).toBeInTheDocument()
    expect(screen.queryByText('version not checked')).not.toBeInTheDocument()
    expect(screen.queryByRole('button')).not.toBeInTheDocument()
  })

  it('keeps the pending button and the answer when the view loses its probe mid-check', async () => {
    let finish: (view: CodeEnvironmentView) => void = () => undefined
    const check = vi.fn(() => new Promise<CodeEnvironmentView>((resolve) => (finish = resolve)))
    const { rerender } = render(
      <InterpreterSection probe={UNCHECKED} source={LOCAL} check={check} />
    )
    await userEvent.click(button()!)

    // §2.1: a GET landing mid-check answers `probe: null` when the cache entry is gone.
    rerender(<InterpreterSection probe={null} source={LOCAL} check={check} />)

    expect(screen.getByRole('button', { name: 'Checking…' })).toBeDisabled()
    expect(screen.getByText('version not checked')).toBeInTheDocument()

    await act(async () => finish(answer(CHECKED)))

    expect(screen.getByText('3.12.7')).toBeInTheDocument()
    expect(screen.queryByText('version not checked')).not.toBeInTheDocument()
    expect(screen.queryByRole('button')).not.toBeInTheDocument()

    // The next probe the view brings replaces the answer, as ever.
    rerender(<InterpreterSection probe={PROBE} source={LOCAL} check={check} />)
    expect(screen.queryByText('3.12.7')).not.toBeInTheDocument()
    expect(screen.getByText('3.12.4')).toBeInTheDocument()
  })

  it('still says why the check failed when the view lost its probe mid-check', async () => {
    let fail: (reason: unknown) => void = () => undefined
    const check = vi.fn(() => new Promise<CodeEnvironmentView>((_, reject) => (fail = reject)))
    const { rerender } = render(
      <InterpreterSection probe={UNCHECKED} source={LOCAL} check={check} />
    )
    await userEvent.click(button()!)
    rerender(<InterpreterSection probe={null} source={LOCAL} check={check} />)

    await act(async () => fail(new ApiError(409, 'check_in_progress', 'server text')))

    expect(screen.getByRole('alert')).toHaveTextContent(CHECK_VERSIONS_BUSY_NOTE)
    expect(screen.queryByRole('button')).not.toBeInTheDocument()
  })

  it('lets a later probe from the view replace the checked answer', async () => {
    const check = vi.fn(async () => answer(CHECKED))
    const { rerender } = render(
      <InterpreterSection probe={UNCHECKED} source={LOCAL} check={check} />
    )
    await userEvent.click(button()!)
    expect(await screen.findByText('3.12.7')).toBeInTheDocument()

    rerender(<InterpreterSection probe={PROBE} source={LOCAL} check={check} />)

    expect(screen.queryByText('3.12.7')).not.toBeInTheDocument()
    expect(screen.getByText('3.12.4')).toBeInTheDocument()
  })

  it('shows the error and offers the button again when the check fails', async () => {
    const check = vi
      .fn<() => Promise<CodeEnvironmentView>>()
      .mockRejectedValue(new ApiError(409, 'check_in_progress', 'server text'))
    render(<InterpreterSection probe={UNCHECKED} source={LOCAL} check={check} />)

    await userEvent.click(button()!)

    expect(await screen.findByRole('alert')).toHaveTextContent(CHECK_VERSIONS_BUSY_NOTE)
    expect(screen.queryByText('server text')).not.toBeInTheDocument()
    expect(button()).toBeEnabled()
    expect(screen.getByText('version not checked')).toBeInTheDocument()
  })
})

describe('ProposalSection', () => {
  it('renders a requirement without a specifier as its bare name', () => {
    render(
      <ProposalSection
        requirementCount={1}
        proposal={{
          split: false,
          environments: [
            {
              name: 'default',
              source_files: ['requirements.txt'],
              requirements: [{ name: 'numpy', specifier: '', source_file: 'requirements.txt' }]
            }
          ]
        }}
      />
    )
    expect(screen.getByText('numpy')).toBeInTheDocument()
    expect(screen.getByText('1 requirement')).toBeInTheDocument()
  })
})

describe('Section', () => {
  it('staggers by index', () => {
    render(
      <Section title="Conflicts" index={3}>
        <span>body</span>
      </Section>
    )
    const region = screen.getByRole('region', { name: 'Conflicts' })
    expect(region).toHaveStyle({ animationDelay: `${3 * SECTION_STAGGER_MS}ms` })
  })
})
