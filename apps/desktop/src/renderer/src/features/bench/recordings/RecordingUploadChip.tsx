/**
 * The sessions bar's pending chip of a recording file (live-bench.md §11, §15): `<name> ·
 * uploading N%`, `reading topics`, `checking`, each with Cancel; kept through a failed job read
 * with the stale line of decision 35; a failure's fixed line (role `alert`) with Retry. The name
 * is React text only.
 */
import { BENCH_COPY } from '../benchCopy.constants'
import type { RecordingChip } from './useRecordingImport'

const COPY = BENCH_COPY.recording.chip

export interface RecordingUploadChipProps {
  chip: RecordingChip
  onCancel: () => void
  onRetry: () => void
}

function chipWords(chip: RecordingChip): string {
  if (chip.phase === 'uploading') return COPY.uploading(chip.name, chip.pct)
  if (chip.phase === 'failed') return BENCH_COPY.recording.failed[chip.reason]
  return chip.phase === 'reading' ? COPY.reading(chip.name) : COPY.judging(chip.name)
}

function ChipButton({ label, onClick }: { label: string; onClick: () => void }): React.JSX.Element {
  return (
    <button type="button" className="bench-sessions-bar__link" onClick={onClick}>
      {label}
    </button>
  )
}

export function RecordingUploadChip({
  chip,
  onCancel,
  onRetry
}: RecordingUploadChipProps): React.JSX.Element {
  const failed = chip.phase === 'failed'
  const stale = 'staleMs' in chip && chip.staleMs !== null ? chip.staleMs : null
  return (
    <span className="bench-sessions-bar__upload" data-phase={chip.phase} title={chip.name}>
      <span className="bench-sessions-bar__upload-words" role={failed ? 'alert' : undefined}>
        {chipWords(chip)}
      </span>
      {stale !== null && (
        <span className="bench-sessions-bar__upload-stale">{BENCH_COPY.header.stale(stale)}</span>
      )}
      {failed && <ChipButton label={COPY.retry} onClick={onRetry} />}
      <ChipButton label={COPY.cancel} onClick={onCancel} />
    </span>
  )
}
