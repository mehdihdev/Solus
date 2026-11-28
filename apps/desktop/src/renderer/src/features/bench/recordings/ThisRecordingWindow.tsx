/**
 * The This recording window (SOLUSDEV-330 P6; spec 1.19 `window`; live-bench.md §6 "This
 * recording"), span 2, in a converted recording's session view only. Each line shows only when it
 * applies, from the topics read. Every name is a bag's untrusted text: React text only.
 */
import type { JSX } from 'react'
import { BENCH_COPY } from '../benchCopy.constants'
import { durationWords } from '../sessions/recordedSessionModel'
import { BenchWindowFrame } from '../windows/BenchWindowFrame'
import type { RecordingTopics } from './recordingApi'
import '../windows/benchWindows.css'

const W = BENCH_COPY.recording.window

export interface ThisRecordingWindowProps {
  topics: RecordingTopics
  /** The last topics read failed: these lines are the last good answer's. */
  stale?: boolean
}

/** The lines that always show. A topic cut into channels (a JointState's joints) counts once;
 *  it is mapped when any of its channels is. */
function headLines(topics: RecordingTopics): string[] {
  const all = new Set(topics.channels.map((c) => c.topic))
  const mapped = new Set(topics.channels.filter((c) => c.partId !== null).map((c) => c.topic))
  return [
    W.length(topics.fileName, durationWords(topics.durationMs)),
    W.mapped(all.size, mapped.size),
    topics.format === 'mcap' ? W.outsideMcap : W.outside,
    W.noPart,
    W.baselineless
  ]
}

/** The lines that show only when they apply, in the wireflow's order. */
function noteLines(topics: RecordingTopics): string[] {
  const hint = topics.robotHintName
  const notes: Array<string | null> = [
    topics.unchecked > 0 ? W.unchecked(topics.unchecked) : null,
    hint !== null && hint !== '' ? W.hint(hint, topics.robotHintOverlap) : null,
    topics.rebased ? W.rebased : null,
    topics.channelsCut > 0 ? W.cut(topics.channelsCut) : null,
    topics.namesRefused > 0 ? W.refusedNames(topics.namesRefused) : null,
    topics.stop === 'session_cap' ? W.capped : null,
    topics.stop === 'duration_limit' ? W.longCut : null,
    topics.judged === 'failed' ? W.judgedFailed : null
  ]
  return notes.filter((line): line is string => line !== null)
}

export function ThisRecordingWindow({
  topics,
  stale = false
}: ThisRecordingWindowProps): JSX.Element {
  const lines = [...headLines(topics), ...noteLines(topics)]
  return (
    <BenchWindowFrame kind="run" title={W.title} span={2} partIds={[]} findingIds={[]}>
      <ul className="bench-recording" data-stale={stale ? '' : undefined}>
        {lines.map((line) => (
          <li key={line} className="bench-recording__line" title={line}>
            {line}
          </li>
        ))}
      </ul>
    </BenchWindowFrame>
  )
}
