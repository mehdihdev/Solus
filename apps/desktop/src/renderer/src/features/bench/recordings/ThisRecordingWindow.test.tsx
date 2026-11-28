// SOLUSDEV-330 P6-23 (spec 1.19 `window`; live-bench.md §6 "This recording"): every line shows
// exactly when it applies, and a bag's names are React text, never markup.
import { cleanup, render, screen } from '@testing-library/react'
import { afterEach, describe, expect, it } from 'vitest'
import { BENCH_COPY } from '../benchCopy.constants'
import type { RecordingChannel, RecordingTopics } from './recordingApi'
import { ThisRecordingWindow } from './ThisRecordingWindow'

const W = BENCH_COPY.recording.window

function channel(deviceId: string, partId: string | null): RecordingChannel {
  return {
    deviceId,
    topic: deviceId,
    type: 'sensor_msgs/msg/Imu',
    kind: 'scalar',
    count: 10,
    rateHz: 10,
    firstAt: null,
    lastAt: null,
    signals: [],
    reason: null,
    partId
  }
}

function topics(extra: Partial<RecordingTopics> = {}): RecordingTopics {
  return {
    fileName: 'run_0412.db3',
    format: 'ros2_db3',
    durationMs: 372_000,
    rebased: false,
    channels: [channel('/a', 'part-1'), channel('/b', null), channel('/c', 'part-2')],
    channelsCut: 0,
    namesRefused: 0,
    messagesLate: 0,
    stop: null,
    judged: 'done',
    unchecked: 0,
    robotHintName: null,
    robotHintOverlap: 0,
    candidates: {},
    ...extra
  }
}

const lines = (): string[] => screen.getAllByRole('listitem').map((li) => li.textContent ?? '')

afterEach(cleanup)

describe('ThisRecordingWindow', () => {
  it('a plain bag: its name and length, the topics, outside Solus, no part, no baseline', () => {
    render(<ThisRecordingWindow topics={topics()} />)
    expect(screen.getByRole('heading', { name: W.title })).toBeTruthy()
    expect(lines()).toEqual([
      W.length('run_0412.db3', '6 min 12 s'),
      W.mapped(3, 2),
      W.outside,
      W.noPart,
      W.baselineless
    ])
  })

  it('the format picks the outside line: MCAP or ROS 2 bag', () => {
    render(<ThisRecordingWindow topics={topics({ format: 'mcap', fileName: 'x.mcap' })} />)
    expect(lines()).toContain(W.outsideMcap)
    expect(lines()).not.toContain(W.outside)
  })

  it('the length reads seconds alone under a minute, and hours past one', () => {
    render(<ThisRecordingWindow topics={topics({ durationMs: 42_000 })} />)
    expect(lines()[0]).toBe(W.length('run_0412.db3', '42 s'))
    cleanup()
    render(<ThisRecordingWindow topics={topics({ durationMs: 3_780_000 })} />)
    expect(lines()[0]).toBe(W.length('run_0412.db3', '1 h 3 min'))
  })

  it('P11-B item 2: the length rounds up to the whole second, as the session line does', () => {
    render(<ThisRecordingWindow topics={topics({ durationMs: 11_990 })} />)
    expect(lines()[0]).toBe(W.length('run_0412.db3', '12 s'))
    cleanup()
    render(<ThisRecordingWindow topics={topics({ durationMs: 59_400 })} />)
    expect(lines()[0]).toBe(W.length('run_0412.db3', '1 min 0 s'))
  })

  it('one topic reads in the singular', () => {
    render(<ThisRecordingWindow topics={topics({ channels: [channel('/a', null)] })} />)
    expect(lines()).toContain(W.mapped(1, 0))
    expect(W.mapped(1, 0)).toBe('1 topic · 0 mapped to parts')
  })
})

describe('ThisRecordingWindow: the lines that show only when they apply', () => {
  it('each conditional line shows exactly when it applies', () => {
    render(
      <ThisRecordingWindow
        topics={topics({
          unchecked: 2,
          robotHintName: 'rover',
          robotHintOverlap: 5,
          rebased: true,
          channelsCut: 3,
          namesRefused: 1,
          stop: 'session_cap',
          judged: 'failed'
        })}
      />
    )
    const shown = lines()
    for (const line of [
      W.unchecked(2),
      W.hint('rover', 5),
      W.rebased,
      W.cut(3),
      W.refusedNames(1),
      W.capped,
      W.judgedFailed,
      W.baselineless
    ]) {
      expect(shown).toContain(line)
    }
    expect(shown).not.toContain(W.longCut)
  })

  it('the long cut reads only for duration_limit; no zero counts, no hint without a name', () => {
    render(
      <ThisRecordingWindow
        topics={topics({ stop: 'duration_limit', robotHintName: null, robotHintOverlap: 4 })}
      />
    )
    const shown = lines()
    expect(shown).toContain(W.longCut)
    expect(shown).not.toContain(W.capped)
    expect(shown.some((l) => l.startsWith('Its topics match'))).toBe(false)
    expect(shown).not.toContain(W.unchecked(0))
    expect(shown).not.toContain(W.cut(0))
    expect(shown).not.toContain(W.refusedNames(0))
    expect(shown).not.toContain(W.rebased)
    expect(shown).not.toContain(W.judgedFailed)
  })

  it('a pending judging is not a failed one', () => {
    render(<ThisRecordingWindow topics={topics({ judged: 'pending' })} />)
    expect(lines()).not.toContain(W.judgedFailed)
  })
})

describe('ThisRecordingWindow: names, staleness and its place', () => {
  it('names are text: a file and a robot named like markup render as text', () => {
    const evil = '<img src=x onerror=alert(1)>'
    const { container } = render(
      <ThisRecordingWindow
        topics={topics({ fileName: evil, robotHintName: evil, robotHintOverlap: 1 })}
      />
    )
    expect(container.querySelector('img')).toBeNull()
    expect(lines()).toContain(W.length(evil, '6 min 12 s'))
    expect(lines()).toContain(W.hint(evil, 1))
  })

  it('a stale read keeps its lines, marked stale', () => {
    const { container } = render(<ThisRecordingWindow topics={topics()} stale />)
    expect(container.querySelector('[data-stale]')).not.toBeNull()
    expect(lines()[0]).toBe(W.length('run_0412.db3', '6 min 12 s'))
  })

  it('sits in the grid at span 2', () => {
    const { container } = render(<ThisRecordingWindow topics={topics()} />)
    expect(container.querySelector('[data-span="2"]')).not.toBeNull()
  })
})
