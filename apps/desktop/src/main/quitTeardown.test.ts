import { describe, expect, it, vi } from 'vitest'
import { createQuitTeardown } from './quitTeardown'

const quitEvent = (): { preventDefault: ReturnType<typeof vi.fn> } => ({ preventDefault: vi.fn() })
const settle = (): Promise<void> => new Promise((resolve) => setTimeout(resolve))

describe('createQuitTeardown', () => {
  // SOLUSDEV-342: a second Cmd+Q used to slip past the teardown the first one started.
  it('holds every quit until the one teardown is over, then lets it through', async () => {
    let finish: () => void = () => undefined
    const run = vi.fn(() => new Promise<void>((resolve) => (finish = resolve)))
    const quit = vi.fn()
    const onBeforeQuit = createQuitTeardown(run, quit)
    const [first, second, last] = [quitEvent(), quitEvent(), quitEvent()]
    onBeforeQuit(first)
    onBeforeQuit(second)
    expect(first.preventDefault).toHaveBeenCalledTimes(1)
    expect(second.preventDefault).toHaveBeenCalledTimes(1)
    expect(run).toHaveBeenCalledTimes(1)
    expect(quit).not.toHaveBeenCalled()
    finish()
    await settle()
    expect(quit).toHaveBeenCalledTimes(1)
    onBeforeQuit(last)
    expect(last.preventDefault).not.toHaveBeenCalled()
  })

  it('a teardown that fails still quits', async () => {
    const quit = vi.fn()
    createQuitTeardown(() => Promise.reject(new Error('companion')), quit)(quitEvent())
    await settle()
    expect(quit).toHaveBeenCalledTimes(1)
  })
})
