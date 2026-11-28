// SOLUSDEV-330 P4 review D1.4: the opened session's findings count, read from the session view's
// own detail so the header needs no read of its own. It holds a count only while that view is
// mounted: the view sets it, and forgets it when it goes.
import { afterEach, describe, expect, it } from 'vitest'
import { useOpenedSessionFindings } from './openedSessionFindings'

afterEach(() => {
  useOpenedSessionFindings.getState().forget('run-1')
  useOpenedSessionFindings.getState().forget('run-2')
})

describe('useOpenedSessionFindings', () => {
  it('holds no count for a run until its view says one', () => {
    expect(useOpenedSessionFindings.getState().countOf('run-1')).toBeUndefined()
  })

  it('holds each run’s count apart and replaces it on the next say', () => {
    const { say } = useOpenedSessionFindings.getState()
    say('run-1', 3)
    say('run-2', 0)
    say('run-1', 4)

    expect(useOpenedSessionFindings.getState().countOf('run-1')).toBe(4)
    expect(useOpenedSessionFindings.getState().countOf('run-2')).toBe(0)
  })

  it('forgets a run’s count when its view goes, leaving the others', () => {
    const { say, forget } = useOpenedSessionFindings.getState()
    say('run-1', 3)
    say('run-2', 1)
    forget('run-1')

    expect(useOpenedSessionFindings.getState().countOf('run-1')).toBeUndefined()
    expect(useOpenedSessionFindings.getState().countOf('run-2')).toBe(1)
  })

  it('never mutates the map a reader already holds', () => {
    const { say } = useOpenedSessionFindings.getState()
    const before = useOpenedSessionFindings.getState().counts
    say('run-1', 2)

    expect(before.has('run-1')).toBe(false)
    expect(useOpenedSessionFindings.getState().counts).not.toBe(before)
  })
})
