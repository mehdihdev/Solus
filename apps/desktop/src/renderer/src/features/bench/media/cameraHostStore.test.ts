// SOLUSDEV-330 P5B-07 (spec 1.5, decision 32): the camera host's store. The bench screen feeds
// it while shown; leaving the page keeps only the cameras whose own session records, scoped by
// the workspace session generation.
import { beforeEach, describe, expect, it, vi } from 'vitest'
import type { BenchPart, PartView } from '../benchScreen.types'
import { useWorkspaceStore } from '../../../store/workspaceStore'
import { workspaceSessionGeneration } from '../../graph/workspaceSession'
import {
  cameraStreamRecording,
  closedForGood,
  countKeptOn,
  releaseCloseOf,
  useCameraHostStore,
  type CameraHostFeed,
  type CameraHostState
} from './cameraHostStore'
import { useCameraStreamStore, type CameraStreamEntry } from './cameraStreamStore'
import type { CameraStreamState } from './useCameraStream'

const CAM_A = '00000000-0000-4000-8000-0000000000a1'
const CAM_B = '00000000-0000-4000-8000-0000000000b2'
const SESSION_1 = '00000000-0000-4000-8000-000000000101'
const SESSION_2 = '00000000-0000-4000-8000-000000000102'

const chsView = (id: string): PartView => ({
  entity_id: id,
  name: `cam ${id.slice(-2)}`,
  model: null,
  root_id: id,
  robot_id: null,
  robot_name: null,
  robot_in_graph: null,
  in_graph: true,
  plain: false,
  device_keys: [`usb:${id}`],
  channels: [],
  limits: [],
  bands: [],
  status: { kind: 'connected', at: null, session_id: null },
  subassembly: null,
  cad_node_id: null,
  truncated: false
})
const chsPart = (id: string): BenchPart => ({
  partId: id,
  itemId: id,
  addedAt: 1,
  view: chsView(id),
  kind: 'camera'
})

function chsFeed(change: Partial<CameraHostFeed> = {}): CameraHostFeed {
  return {
    generation: workspaceSessionGeneration(),
    projectId: 'p1',
    email: 'a@example.test',
    parts: [chsPart(CAM_A), chsPart(CAM_B)],
    cameraSessions: new Map([
      [CAM_A, SESSION_1],
      [CAM_B, SESSION_2]
    ]),
    sessionsRead: true,
    recordingSessions: new Set<string>(),
    benchRecording: false,
    ...change
  }
}

const LIVE: CameraStreamState = {
  stream: null,
  phase: 'live',
  link: 'open',
  fps: 15,
  width: 640,
  height: 360,
  behindMs: 200,
  lastFrameAt: 1_000,
  recording: false,
  encoderFailed: false
}

function chsEntry(
  stream: Partial<CameraStreamState> = {},
  sessionId: string | null = null
): CameraStreamEntry {
  return { stream: { ...LIVE, ...stream }, pick: null, choose: vi.fn(), forget: vi.fn(), sessionId }
}

const chsStore = (): CameraHostState => useCameraHostStore.getState()
const chsKept = (): [string, string][] => [...chsStore().kept.entries()]

function chsPublish(entries: Record<string, CameraStreamEntry>): void {
  useCameraStreamStore.setState({ entries })
}

/** Feeds the bench's state, publishes the captures, then leaves the page. */
function chsLeave(
  change: Partial<CameraHostFeed>,
  entries: Record<string, CameraStreamEntry>
): void {
  chsStore().feedFromBench(chsFeed(change))
  chsPublish(entries)
  chsStore().leaveBench()
}

beforeEach(() => {
  useWorkspaceStore.getState().reset()
  useCameraStreamStore.setState({ entries: {} })
  chsStore().reset()
})

describe('cameraHostStore feedFromBench', () => {
  it('takes a feed of the current generation, on the page, with nothing kept', () => {
    const feed = chsFeed()
    chsStore().feedFromBench(feed)

    expect(chsStore().feed).toBe(feed)
    expect(chsStore().onPage).toBe(true)
    expect(chsStore().kept.size).toBe(0)
  })

  it('ignores a feed of another generation', () => {
    chsStore().feedFromBench(chsFeed({ generation: workspaceSessionGeneration() - 1 }))

    expect(chsStore().feed).toBeNull()
    expect(chsStore().onPage).toBe(false)
  })

  it('does not change the state for a feed equal by content', () => {
    chsStore().feedFromBench(chsFeed({ recordingSessions: new Set([SESSION_1]) }))
    const before = chsStore()

    chsStore().feedFromBench(
      chsFeed({
        parts: [chsPart(CAM_A), chsPart(CAM_B)],
        cameraSessions: new Map([
          [CAM_B, SESSION_2],
          [CAM_A, SESSION_1]
        ]),
        recordingSessions: new Set([SESSION_1])
      })
    )

    expect(chsStore()).toBe(before)
  })

  it('takes a feed whose content moved', () => {
    chsStore().feedFromBench(chsFeed())
    const moves: Partial<CameraHostFeed>[] = [
      { recordingSessions: new Set([SESSION_1]) },
      { cameraSessions: new Map([[CAM_A, SESSION_1]]) },
      {
        cameraSessions: new Map([
          [CAM_A, SESSION_2],
          [CAM_B, SESSION_2]
        ])
      },
      { parts: [chsPart(CAM_A)] },
      {
        parts: [{ ...chsPart(CAM_A), view: { ...chsView(CAM_A), name: 'renamed' } }, chsPart(CAM_B)]
      },
      { sessionsRead: false },
      { benchRecording: true },
      { email: null },
      { projectId: 'p2' }
    ]
    for (const move of moves) {
      const feed = chsFeed(move)
      chsStore().feedFromBench(feed)
      expect(chsStore().feed).toBe(feed)
    }
  })

  it('back on the page, the same feed brings the page back and clears what was kept', () => {
    chsLeave({ recordingSessions: new Set([SESSION_1]) }, { [CAM_A]: chsEntry() })
    expect(chsKept()).toEqual([[CAM_A, SESSION_1]])

    chsStore().feedFromBench(chsFeed({ recordingSessions: new Set([SESSION_1]) }))

    expect(chsStore().onPage).toBe(true)
    expect(chsStore().kept.size).toBe(0)
  })
})

describe('cameraHostStore leaveBench keeps', () => {
  it('a live camera whose session the read list shows recording', () => {
    chsLeave(
      { recordingSessions: new Set([SESSION_1]) },
      { [CAM_A]: chsEntry(), [CAM_B]: chsEntry() }
    )

    expect(chsStore().onPage).toBe(false)
    expect(chsKept()).toEqual([[CAM_A, SESSION_1]])
  })

  it('an opening camera whose socket says it records, though the list does not', () => {
    chsLeave({}, { [CAM_A]: chsEntry({ phase: 'opening', recording: true }), [CAM_B]: chsEntry() })

    expect(chsKept()).toEqual([[CAM_A, SESSION_1]])
  })

  it("every camera with a sender and a session while this screen's own Record is on", () => {
    chsLeave(
      { benchRecording: true },
      { [CAM_A]: chsEntry(), [CAM_B]: chsEntry({ link: 'reconnecting' }) }
    )

    expect(chsKept()).toEqual([
      [CAM_A, SESSION_1],
      [CAM_B, SESSION_2]
    ])
  })

  it('two cameras of one session, both under that session', () => {
    chsLeave(
      {
        cameraSessions: new Map([
          [CAM_A, SESSION_1],
          [CAM_B, SESSION_1]
        ]),
        recordingSessions: new Set([SESSION_1])
      },
      { [CAM_A]: chsEntry(), [CAM_B]: chsEntry() }
    )

    expect(chsKept()).toEqual([
      [CAM_A, SESSION_1],
      [CAM_B, SESSION_1]
    ])
  })
})

// Round 1, R2 ruling 1: while the list is stale, or not read yet after a return, `known` names
// only this screen's own young starts. The keep rule then knows a camera's session from the
// camera itself: the session its runner streams on.
describe('cameraHostStore leaveBench, a list that is stale or not read yet', () => {
  const unread = { sessionsRead: false, cameraSessions: new Map<string, string>() }

  it('keeps a recorded camera by the session its runner streams on (a stale list)', () => {
    chsLeave(
      { ...unread, recordingSessions: new Set([SESSION_1]) },
      { [CAM_A]: chsEntry({}, SESSION_1), [CAM_B]: chsEntry({}, SESSION_2) }
    )

    expect(chsKept()).toEqual([[CAM_A, SESSION_1]])
  })

  it("the feed's own session wins over the runner's", () => {
    chsLeave(
      { cameraSessions: new Map([[CAM_A, SESSION_2]]), recordingSessions: new Set([SESSION_2]) },
      { [CAM_A]: chsEntry({}, SESSION_1) }
    )

    expect(chsKept()).toEqual([[CAM_A, SESSION_2]])
  })

  it('keeps nothing when neither the feed nor the runner knows a session, or none records', () => {
    chsLeave({ ...unread, recordingSessions: new Set([SESSION_1]) }, { [CAM_A]: chsEntry() })
    expect(chsKept()).toEqual([])

    chsStore().reset()
    chsLeave(unread, { [CAM_A]: chsEntry({}, SESSION_1) })
    expect(chsKept()).toEqual([])
  })

  it('a return before the first read, then a leave, keeps the kept camera', () => {
    chsLeave({ recordingSessions: new Set([SESSION_1]) }, { [CAM_A]: chsEntry({}, SESSION_1) })
    expect(chsKept()).toEqual([[CAM_A, SESSION_1]])

    // Back: the parts are read, the list is not (an overview-only recording: no socket record).
    chsStore().feedFromBench(chsFeed({ ...unread, recordingSessions: new Set() }))
    expect(chsStore().onPage).toBe(true)
    chsStore().leaveBench()

    expect(chsKept()).toEqual([[CAM_A, SESSION_1]])
  })

  it('a return whose list is then read decides from that list alone', () => {
    chsLeave({ recordingSessions: new Set([SESSION_1]) }, { [CAM_A]: chsEntry({}, SESSION_1) })
    chsStore().feedFromBench(chsFeed({ ...unread, recordingSessions: new Set() }))
    chsStore().feedFromBench(chsFeed({ recordingSessions: new Set() }))
    chsStore().feedFromBench(chsFeed({ ...unread, recordingSessions: new Set() }))

    chsStore().leaveBench()

    expect(chsKept()).toEqual([])
  })

  it('a return of another generation carries nothing over', () => {
    chsLeave({ recordingSessions: new Set([SESSION_1]) }, { [CAM_A]: chsEntry({}, SESSION_1) })
    useWorkspaceStore.setState({ project: { id: 'p2', name: 'Other' } })
    chsStore().feedFromBench(chsFeed({ ...unread, projectId: 'p2', recordingSessions: new Set() }))

    chsStore().leaveBench()

    expect(chsKept()).toEqual([])
  })
})

describe('cameraHostStore leaveBench keeps nothing', () => {
  const recording = { recordingSessions: new Set([SESSION_1, SESSION_2]), benchRecording: true }

  it('for a camera with no sender', () => {
    chsLeave(recording, { [CAM_A]: chsEntry({ link: null }), [CAM_B]: chsEntry({ link: null }) })
    expect(chsKept()).toEqual([])
  })

  it('for a camera the feed names no session for', () => {
    chsLeave({ ...recording, cameraSessions: new Map() }, { [CAM_A]: chsEntry() })
    expect(chsKept()).toEqual([])
  })

  it('for a camera nothing says records', () => {
    chsLeave({}, { [CAM_A]: chsEntry(), [CAM_B]: chsEntry({ recording: false }) })
    expect(chsKept()).toEqual([])
  })

  it('for a camera not opening or live, or with no capture at all', () => {
    for (const phase of ['no_pick', 'failed', 'ended'] as const) {
      chsStore().reset()
      chsLeave(recording, { [CAM_A]: chsEntry({ phase }) })
      expect(chsKept()).toEqual([])
    }
    chsStore().reset()
    chsLeave(recording, {})
    expect(chsKept()).toEqual([])
  })

  it('for a part that is no longer among the fed parts', () => {
    chsLeave({ ...recording, parts: [chsPart(CAM_B)] }, { [CAM_A]: chsEntry() })
    expect(chsKept()).toEqual([])
  })

  it('with no feed', () => {
    chsPublish({ [CAM_A]: chsEntry({ recording: true }) })
    chsStore().leaveBench()
    expect(chsKept()).toEqual([])
    expect(chsStore().onPage).toBe(false)
  })

  it('with a feed of a generation that has passed (a project change), and drops that feed', () => {
    chsStore().feedFromBench(chsFeed(recording))
    chsPublish({ [CAM_A]: chsEntry() })
    useWorkspaceStore.setState({ project: { id: 'p2', name: 'Other' } })

    chsStore().leaveBench()

    expect(chsKept()).toEqual([])
    expect(chsStore().feed).toBeNull()
    expect(chsStore().onPage).toBe(false)
  })
})

describe('cameraHostStore after leaving', () => {
  it('a second leave before the bench fed again changes nothing', () => {
    chsLeave({ recordingSessions: new Set([SESSION_1]) }, { [CAM_A]: chsEntry() })
    const before = chsStore()
    chsPublish({ [CAM_A]: chsEntry(), [CAM_B]: chsEntry({ recording: true }) })

    chsStore().leaveBench()

    expect(chsStore()).toBe(before)
  })

  it('release drops the named parts only, and naming none it keeps changes nothing', () => {
    chsLeave({ benchRecording: true }, { [CAM_A]: chsEntry(), [CAM_B]: chsEntry() })

    chsStore().release([CAM_A])
    expect(chsKept()).toEqual([[CAM_B, SESSION_2]])

    const before = chsStore()
    chsStore().release(['other', CAM_A])
    chsStore().release([])
    expect(chsStore()).toBe(before)
  })

  it('reset clears the feed, the page and what was kept', () => {
    chsLeave({ benchRecording: true }, { [CAM_A]: chsEntry() })

    chsStore().reset()

    expect(chsStore().feed).toBeNull()
    expect(chsStore().onPage).toBe(false)
    expect(chsStore().kept.size).toBe(0)
  })

  it('counts the kept cameras that are on: opening or live, never an ended or a missing one', () => {
    const kept = new Map([
      [CAM_A, SESSION_1],
      [CAM_B, SESSION_1],
      ['cam-c', SESSION_2],
      ['cam-d', SESSION_2]
    ])
    const entries = {
      [CAM_A]: chsEntry(),
      [CAM_B]: chsEntry({ phase: 'opening' }),
      'cam-c': chsEntry({ phase: 'ended' })
    }

    expect(countKeptOn(kept, entries)).toBe(2)
    expect(countKeptOn(new Map(), entries)).toBe(0)
  })
})

// Round 2, R4 ruling 4: a camera whose socket the server closed for good (`closed`: its 1000, the
// session ended; `failed`: a close that does not retry) is not kept; one reconnecting is.
describe('cameraHostStore leaveBench, a link the server closed for good', () => {
  const stale = {
    sessionsRead: false,
    cameraSessions: new Map<string, string>(),
    recordingSessions: new Set([SESSION_1])
  }

  it.each(['closed', 'failed'] as const)('does not keep a camera whose link is %s', (link) => {
    chsLeave(stale, { [CAM_A]: chsEntry({ link }, SESSION_1) })
    expect(chsKept()).toEqual([])
  })

  it('nor one carried from the last leave', () => {
    chsLeave({ recordingSessions: new Set([SESSION_1]) }, { [CAM_A]: chsEntry({}, SESSION_1) })
    chsStore().feedFromBench(chsFeed({ ...stale, recordingSessions: new Set() }))
    chsPublish({ [CAM_A]: chsEntry({ link: 'closed' }, SESSION_1) })

    chsStore().leaveBench()

    expect(chsKept()).toEqual([])
  })

  it.each(['open', 'connecting', 'reconnecting'] as const)('keeps one whose link is %s', (link) => {
    chsLeave(stale, { [CAM_A]: chsEntry({ link }, SESSION_1) })
    expect(chsKept()).toEqual([[CAM_A, SESSION_1]])
  })

  it('closedForGood reads closed and failed only', () => {
    expect(closedForGood(chsEntry({ link: 'closed' }))).toBe(true)
    expect(closedForGood(chsEntry({ link: 'failed' }))).toBe(true)
    expect(closedForGood(chsEntry({ link: 'reconnecting' }))).toBe(false)
    expect(closedForGood(chsEntry({ link: null }))).toBe(false)
    expect(closedForGood(undefined)).toBe(false)
  })
})

// Round 2, R4 ruling 5: the bench's visits, the reset key of the host's silent boundaries.
describe('cameraHostStore visit', () => {
  it('counts a feed after the page was off; a feed on the page is the same visit', () => {
    const first = chsStore().visit
    chsStore().feedFromBench(chsFeed())
    expect(chsStore().visit).toBe(first + 1)
    chsStore().feedFromBench(chsFeed({ benchRecording: true }))
    expect(chsStore().visit).toBe(first + 1)

    chsStore().leaveBench()
    chsStore().feedFromBench(chsFeed())

    expect(chsStore().visit).toBe(first + 2)
  })

  it('only ever grows: a reset does not take it back', () => {
    chsStore().feedFromBench(chsFeed())
    const seen = chsStore().visit
    chsStore().reset()
    expect(chsStore().visit).toBe(seen)
    chsStore().feedFromBench(chsFeed())
    expect(chsStore().visit).toBe(seen + 1)
  })
})

// Round 2, R4 ruling 6: a release that is a fault (the away read refused for good) closes the
// camera's stream as a capture that ended (4000); every other release is a stop (1000).
describe('cameraHostStore release, and how the released stream closes', () => {
  it('a fault release closes as a capture that ended, that camera only', () => {
    chsLeave({ benchRecording: true }, { [CAM_A]: chsEntry(), [CAM_B]: chsEntry() })

    chsStore().release([CAM_A], 'capture_ended')

    expect(chsKept()).toEqual([[CAM_B, SESSION_2]])
    expect(releaseCloseOf(CAM_A)).toBe('capture_ended')
    expect(releaseCloseOf(CAM_B)).toBe('stopped')
  })

  it('a plain release is a stop', () => {
    chsLeave({ benchRecording: true }, { [CAM_A]: chsEntry(), [CAM_B]: chsEntry() })
    chsStore().release([CAM_A])
    expect(releaseCloseOf(CAM_A)).toBe('stopped')
  })

  it.each(['a return to the page', 'a reset'])('%s forgets the fault', (what) => {
    chsLeave({ benchRecording: true }, { [CAM_A]: chsEntry() })
    chsStore().release([CAM_A], 'capture_ended')

    if (what === 'a reset') chsStore().reset()
    else chsStore().feedFromBench(chsFeed())

    expect(releaseCloseOf(CAM_A)).toBe('stopped')
  })
})

// Round 3, R6 ruling 6 (findings #2, #9): a runner its boundary took away is a fault too. The mark
// touches nothing else: the camera stays kept, and the next visit forgets it.
describe('cameraHostStore markFaulted', () => {
  it('makes the stream close as a capture that ended, and touches nothing else', () => {
    chsLeave({ benchRecording: true }, { [CAM_A]: chsEntry(), [CAM_B]: chsEntry() })
    const before = chsStore()

    chsStore().markFaulted([CAM_A])

    expect(releaseCloseOf(CAM_A)).toBe('capture_ended')
    expect(releaseCloseOf(CAM_B)).toBe('stopped')
    const after = chsStore()
    expect(after.kept).toBe(before.kept)
    expect(after.feed).toBe(before.feed)
    expect([after.onPage, after.visit, after.carried]).toEqual([
      before.onPage,
      before.visit,
      before.carried
    ])
  })

  it('changes nothing when the parts are marked already, and the next visit forgets it', () => {
    chsLeave({ benchRecording: true }, { [CAM_A]: chsEntry() })
    chsStore().markFaulted([CAM_A])
    const marked = chsStore()
    chsStore().markFaulted([CAM_A])
    expect(chsStore()).toBe(marked)

    chsStore().feedFromBench(chsFeed())
    expect(releaseCloseOf(CAM_A)).toBe('stopped')
  })
})

// SOLUSDEV-330 P5b D13 (ruling H1.5): the one reader of "the camera's own stream records", the
// keep rule's and the take-off's.
describe('cameraStreamRecording', () => {
  it("reads the camera's capture in the stream store: its socket's record on", () => {
    chsPublish({ [CAM_A]: chsEntry({ recording: true }), [CAM_B]: chsEntry() })

    expect(cameraStreamRecording(CAM_A)).toBe(true)
    expect(cameraStreamRecording(CAM_B)).toBe(false)
    expect(cameraStreamRecording('no-capture')).toBe(false)
  })

  it('reads the entries it is given instead of the store', () => {
    chsPublish({ [CAM_A]: chsEntry({ recording: true }) })
    const entries = { [CAM_A]: chsEntry(), [CAM_B]: chsEntry({ recording: true }) }

    expect(cameraStreamRecording(CAM_A, entries)).toBe(false)
    expect(cameraStreamRecording(CAM_B, entries)).toBe(true)
  })
})
