import { describe, expect, it } from 'vitest'
import type { RunSummary } from '../runs/runsApi'
import { sessionChipLabel, sessionChips, sessionsCountLabel } from './benchSessionChips'

const at = (day: number, hour: number, minute: number, second = 0): string =>
  new Date(2026, 10, day, hour, minute, second).toISOString()

const NOW = new Date(2026, 10, 18, 15, 0, 0).getTime()

let serial = 0
const run = (over: Partial<RunSummary>): RunSummary => {
  serial += 1
  return {
    id: `00000000-0000-4000-8000-${String(serial).padStart(12, '0')}`,
    robot_id: null,
    session_id: null,
    name: 'Baseline',
    origin: 'live',
    status: 'completed',
    started_at: at(18, 14, 0),
    ended_at: at(18, 14, 2),
    packet_count: 10,
    drop_count: 0,
    artifact_id: null,
    ...over
  }
}

describe('sessionChips', () => {
  it('reads a running run as recording now with its timer', () => {
    const running = run({ status: 'running', started_at: at(18, 14, 59, 18), ended_at: null })
    const [chip] = sessionChips([running], NOW)
    expect(chip.label).toBe('Recording now · 00:42')
    expect(chip.tone).toBe('recording')
    expect(chip.run).toBe(running)
  })

  it('reads a run of today with its name, duration and today', () => {
    expect(sessionChipLabel(run({}), NOW)).toBe('Baseline · 2 min · today')
  })

  it('reads a run of yesterday with Yesterday first', () => {
    const yesterday = run({
      name: 'pick and place',
      started_at: at(17, 10, 0),
      ended_at: at(17, 10, 12)
    })
    expect(sessionChipLabel(yesterday, NOW)).toBe('Yesterday · pick and place · 12 min')
  })

  it('reads an older run with its day and month', () => {
    const older = run({
      name: 'pick and place',
      started_at: at(17, 10, 0),
      ended_at: at(17, 10, 12)
    })
    const later = new Date(2026, 10, 20, 9, 0).getTime()
    expect(sessionChipLabel(older, later)).toBe('17 Nov · pick and place · 12 min')
  })

  it('uses the start time of a run with no name', () => {
    const unnamed = run({ name: '  ', started_at: at(18, 14, 5), ended_at: at(18, 14, 8) })
    expect(sessionChipLabel(unnamed, NOW)).toBe('today 14:05 · 3 min')
  })
})

describe('sessionChipLabel: a session file is opened, a recording file was recorded', () => {
  it("keeps `opened` for a session file whose recorded origin reads source 'recording'", () => {
    const sessionFile = run({
      name: 'arm.json',
      origin: 'recorded',
      subject: { kind: 'robot', root_id: 'r1', part_ids: [], source: 'recording' },
      ended_at: at(18, 13, 0)
    })
    expect(sessionChipLabel(sessionFile, NOW)).toBe('arm.json · opened today')
  })
})

describe('sessionChips: imports, tones and order', () => {
  // P11-B item 9: a session file's import stamps its end when it is opened; a recording opened from
  // a file keeps its own recorded end, so its chip says `recorded`, not `opened`.
  it('reads an imported run as its file name and the date its chip shows, and marks it', () => {
    const recorded = run({
      name: 'run_0412.mcap',
      origin: 'recorded',
      started_at: at(10, 9, 0),
      ended_at: at(18, 13, 0)
    })
    const fromRecording = run({
      name: 'bench.json',
      subject: { kind: 'recording', root_id: null, part_ids: [], source: 'recording' },
      started_at: at(1, 9, 0),
      ended_at: at(17, 13, 0)
    })
    const chips = sessionChips([recorded, fromRecording], NOW)
    expect(chips.map((chip) => chip.label)).toEqual([
      'run_0412.mcap · opened today',
      'bench.json · recorded yesterday'
    ])
    expect(chips.every((chip) => chip.tone === 'imported')).toBe(true)
    const earlier = run({ name: 'old.json', origin: 'recorded', ended_at: at(17, 8, 0) })
    expect(sessionChipLabel(earlier, new Date(2026, 10, 25).getTime())).toBe(
      'old.json · opened 17 Nov'
    )
  })

  it('marks a finished live run as a plain run', () => {
    expect(sessionChips([run({})], NOW)[0].tone).toBe('run')
  })

  it('lists newest first and at most four', () => {
    const runs = [9, 11, 13, 10, 12].map((hour) =>
      run({ name: `h${hour}`, started_at: at(18, hour, 0), ended_at: at(18, hour, 1) })
    )
    expect(sessionChips(runs, NOW).map((chip) => chip.run.name)).toEqual([
      'h13',
      'h12',
      'h11',
      'h10'
    ])
  })

  it('orders an imported run by when it was opened, not by the time inside its file', () => {
    const opened = run({
      name: 'arm_0311.json',
      origin: 'recorded',
      started_at: at(3, 9, 0),
      ended_at: at(18, 14, 50)
    })
    const live = [
      run({ name: 'A', started_at: at(18, 14, 0), ended_at: at(18, 14, 2) }),
      run({ name: 'B', started_at: at(18, 13, 0), ended_at: at(18, 13, 2) }),
      run({ name: 'C', started_at: at(17, 10, 0), ended_at: at(17, 10, 2) }),
      run({ name: 'D', started_at: at(16, 10, 0), ended_at: at(16, 10, 2) })
    ]
    expect(sessionChips([...live, opened], NOW).map((chip) => chip.run.name)).toEqual([
      'arm_0311.json',
      'A',
      'B',
      'C'
    ])
  })

  it('is empty for no runs and does not change its input', () => {
    const runs = [run({ started_at: at(18, 9, 0) }), run({ started_at: at(18, 10, 0) })]
    const copy = [...runs]
    sessionChips(runs, NOW)
    expect(runs).toEqual(copy)
    expect(sessionChips([], NOW)).toEqual([])
  })

  it('reads a finished run with no end as no time', () => {
    const interrupted = run({ status: 'interrupted', ended_at: null })
    expect(sessionChipLabel(interrupted, NOW)).toBe('Baseline · 0 s · today')
  })
})

// P11-A item 9: a recording shorter than a second, or a second and a bit, never reads `0 s`.
describe('sessionChipLabel: a recorded length', () => {
  it('rounds a recorded length up to the whole second', () => {
    const started = new Date(2026, 10, 18, 14, 0, 0).getTime()
    const short = run({
      started_at: new Date(started).toISOString(),
      ended_at: new Date(started + 940).toISOString()
    })
    expect(sessionChipLabel(short, NOW)).toBe('Baseline · 1 s · today')
  })
})

describe('sessionsCountLabel', () => {
  it('counts the page, marks a next page, and says when nothing is recorded', () => {
    expect(sessionsCountLabel(3, false)).toBe('Sessions · 3')
    expect(sessionsCountLabel(50, true)).toBe('Sessions · 50+')
    expect(sessionsCountLabel(0, false)).toBe('Sessions · 0 · Nothing recorded yet')
  })
})
