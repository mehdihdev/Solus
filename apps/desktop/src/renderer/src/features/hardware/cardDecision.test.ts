import { beforeEach, describe, expect, it, vi } from 'vitest'
import { ConfirmationRefused, decideSolConfirmation } from '../../lib/api/resources'
import { pressOf, shownCard, type CardHandlers } from './cardDecision'
import { openCard } from './testing/cards'

vi.mock('../../lib/api/resources', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../lib/api/resources')>()),
  decideSolConfirmation: vi.fn()
}))

const handlers = (): CardHandlers => ({
  onSend: vi.fn(),
  onAnswer: vi.fn(),
  onDecided: vi.fn(),
  onResume: vi.fn(),
  onReceipt: vi.fn()
})
const step = openCard({ tool: 'hardware.guided_step' }, { kind: 'step', resumes: true })

function press(
  open: ReturnType<typeof openCard>,
  button: 'primary' | 'secondary',
  h: CardHandlers
): Promise<string | null> {
  const shown = shownCard(open, false, false)
  if (!shown) throw new Error('no card')
  return pressOf('p1', shown, button, '', h).run()
}

beforeEach(() => vi.clearAllMocks())

describe('a step card resumes SOL only when the steps ended', () => {
  it('an approval that goes on to the next step does not resume', async () => {
    vi.mocked(decideSolConfirmation).mockResolvedValue({ ok: true, value: { ended: false } })
    const h = handlers()
    await press(step, 'primary', h)
    expect(h.onResume).not.toHaveBeenCalled()
  })

  it('an approval whose outcome says ended resumes', async () => {
    vi.mocked(decideSolConfirmation).mockResolvedValue({ ok: true, value: { ended: true } })
    const h = handlers()
    await press(step, 'primary', h)
    expect(h.onResume).toHaveBeenCalledOnce()
  })

  it('an approval with no value does not resume', async () => {
    vi.mocked(decideSolConfirmation).mockResolvedValue({ ok: true })
    const h = handlers()
    await press(step, 'primary', h)
    expect(h.onResume).not.toHaveBeenCalled()
  })

  it('a reject (Stop or the alternative) resumes', async () => {
    vi.mocked(decideSolConfirmation).mockResolvedValue({ ok: false })
    const h = handlers()
    await press(step, 'secondary', h)
    expect(h.onResume).toHaveBeenCalledOnce()
  })

  it('a refusal resumes', async () => {
    vi.mocked(decideSolConfirmation).mockRejectedValue(new ConfirmationRefused('Over.'))
    const h = handlers()
    expect(await press(step, 'primary', h)).toBe('Over.')
    expect(h.onResume).toHaveBeenCalledOnce()
  })
})

describe('other cards are unchanged', () => {
  it('an approval resumes when the card says so, whatever the outcome', async () => {
    vi.mocked(decideSolConfirmation).mockResolvedValue({ ok: true })
    const h = handlers()
    await press(openCard({}, { kind: 'approval', resumes: true }), 'primary', h)
    expect(h.onResume).toHaveBeenCalledOnce()
  })

  it('a card that does not resume never does', async () => {
    vi.mocked(decideSolConfirmation).mockResolvedValue({ ok: true, value: { ended: true } })
    const h = handlers()
    await press(openCard({ tool: 'hardware.guided_step' }, { resumes: false }), 'primary', h)
    expect(h.onResume).not.toHaveBeenCalled()
  })
})
