/**
 * The bench header (live-bench.md §3, §15): 44 px inside the bench column. Left, the picker, the
 * status chip, the findings chip and the one message slot; right, `+ Add` and Record. An empty
 * bench shows `+ Add` only (and the findings list, with no chip, when SOL cited a finding); a run
 * view shows `Session · <name>` (a converted recording `File · <name>`), the run's findings count (a chip that is not a button, drawn with
 * findings only) and `Back to live`. While a recording runs that was started overview-only, the
 * right side says so, and why, beside the timer. Errors and
 * the save lines sit in the slot, so nothing is inserted above the grid. Presentational: the screen
 * passes the data and the handlers.
 */
import type { ReactNode, Ref } from 'react'
import { Button } from '../../../components/ui/Button'
import type { RecordingOverviewOnly } from '../actions/useBenchRecording'
import { BENCH_COPY } from '../benchCopy.constants'
import type { BenchView } from '../benchScreen.types'
import { BenchFindingsChip, type BenchFindingsChipProps } from './BenchFindingsChip'
import { BenchPicker, type BenchPickerProps } from './BenchPicker'
import { BenchRecordButton, type BenchRecordButtonProps } from './BenchRecordButton'
import { BenchStatusChip, type BenchStatusChipProps } from './BenchStatusChip'
import './benchHeader.css'

/** One line in the header's slot: `error` is an alert, `status` (the save lines) a status. */
export interface BenchHeaderMessage {
  text: string
  tone: 'error' | 'status'
  /** `Retry` after a failed part read. */
  action?: { label: string; onClick: () => void }
  /** Fixed words a screen reader is told in place of `text` (a line that counts every second):
   *  the text is then hidden from the reader and one status says these words. */
  spoken?: string
}

export interface BenchHeaderBarProps {
  view: BenchView
  /** The opened run's name, in a run view. */
  runName?: string
  /** A converted recording's file name, once its topics answered (P6): `File · <name>`. */
  runFile?: string | null
  onBackToLive: () => void
  picker: BenchPickerProps
  status: BenchStatusChipProps
  findings: BenchFindingsChipProps
  record: BenchRecordButtonProps
  /** `+ Add`: the add menu opens under it; the screen keeps the ref as the menu's opener. */
  onAdd: () => void
  addRef?: Ref<HTMLButtonElement>
  addOpen?: boolean
  message?: BenchHeaderMessage | null
  /** In a run view: how many findings the run holds that this reader may see (V9). */
  runFindings?: number
  /** Why the recording that runs keeps an overview only; said beside the timer (V9). */
  overviewOnly?: RecordingOverviewOnly | null
  /** The Stop of a running routine (SOLUSDEV-326 P8; hardware-onboarding.md, "The Live Bench
   *  Stop"): after the header's own controls in every header, a run view's too, so Stop always
   *  lands. The screen hands the control; it draws nothing while no routine moves a robot on
   *  this bench. */
  routineStop?: ReactNode
}

/** The header's words for each reason a recording runs overview-only (V9). */
const OVERVIEW_ONLY_WORDS: Record<RecordingOverviewOnly, string> = {
  project_cap: BENCH_COPY.session.recordingOverviewOnly,
  spool_unavailable: BENCH_COPY.session.recordingSpoolUnavailable,
  unstated: BENCH_COPY.session.recordingOverviewOnlyUnstated
}

function MessageText({ message }: { message: BenchHeaderMessage }): React.JSX.Element {
  const spoken = message.spoken !== undefined
  return (
    <>
      <span
        className="bench-header__message-text"
        role={spoken ? undefined : message.tone === 'error' ? 'alert' : 'status'}
        aria-hidden={spoken ? true : undefined}
        data-tone={message.tone}
        title={message.text}
      >
        {message.text}
      </span>
      {spoken && (
        <span className="bench-header__spoken" role="status">
          {message.spoken}
        </span>
      )}
    </>
  )
}

function MessageSlot({ message }: { message: BenchHeaderMessage | null }): React.JSX.Element {
  return (
    <div className="bench-header__message">
      {message && <MessageText message={message} />}
      {message?.action && (
        <button type="button" className="bench-header__link" onClick={message.action.onClick}>
          {message.action.label}
        </button>
      )}
    </div>
  )
}

/** Where the routine's Stop sits: last in the header's Tab order. Its own failure line is drawn
 *  under the header (benchHeader.css), so nothing moves the grid. Empty while no routine runs. */
function RoutineStopSlot({ children }: { children: ReactNode }): React.JSX.Element | null {
  if (children == null) return null
  return <span className="bench-header__routine-stop">{children}</span>
}

/** The run's findings count, drawn like the live chip but not a button: its list is the session view's. */
function RunFindingsChip({ count }: { count: number }): React.JSX.Element {
  return (
    <span className="bench-findings-chip">
      <span className="bench-findings-chip__button">{BENCH_COPY.findings.chip(count)}</span>
    </span>
  )
}

/** The run's label: `File · <name>` (`--sw`) for a converted recording, else `Session · <name>`. */
function RunLabel({ name, file }: { name: string; file: string | null }): React.JSX.Element {
  if (file === null) return <span className="bench-header__run">{BENCH_COPY.status.run(name)}</span>
  const text = BENCH_COPY.recording.headerFile(file)
  return (
    <span className="bench-header__file" title={text}>
      {text}
    </span>
  )
}

function RunHeader({
  name,
  file,
  findings,
  message,
  onBackToLive,
  routineStop
}: {
  name: string
  file: string | null
  findings: number
  /** The run view's slot: a refusal answering the person's last act (an upload refused while
   *  its first import opened this view), until their next act. */
  message: BenchHeaderMessage | null
  onBackToLive: () => void
  routineStop: ReactNode
}): React.JSX.Element {
  return (
    <header className="bench-header">
      <div className="bench-header__left">
        <RunLabel name={name} file={file} />
        {findings > 0 && <RunFindingsChip count={findings} />}
        <MessageSlot message={message} />
      </div>
      <div className="bench-header__right">
        <Button kind="ghost" size="sm" onClick={onBackToLive}>
          {BENCH_COPY.sessions.backToLive}
        </Button>
        <RoutineStopSlot>{routineStop}</RoutineStopSlot>
      </div>
    </header>
  )
}

interface LiveLeftProps {
  bar: BenchHeaderBarProps
  empty: boolean
}

/** The left of the live header: the picker, the two chips and the message slot. */
function LiveLeft({ bar, empty }: LiveLeftProps): React.JSX.Element {
  const { picker, status, findings, message = null } = bar
  // A finding SOL cited opens whatever the bench holds: its list is drawn on an empty bench too.
  const cited = findings.openOn != null
  return (
    <div className="bench-header__left">
      {!empty && picker.loaded !== false && <BenchPicker {...picker} />}
      {!empty && <BenchStatusChip {...status} />}
      {(!empty || cited) && <BenchFindingsChip {...findings} />}
      <MessageSlot message={message} />
    </div>
  )
}

export function BenchHeaderBar(props: BenchHeaderBarProps): React.JSX.Element {
  const { view, picker, addRef } = props
  if (view.kind === 'run') {
    return (
      <RunHeader
        name={props.runName ?? ''}
        file={props.runFile ?? null}
        findings={props.runFindings ?? 0}
        message={props.message ?? null}
        onBackToLive={props.onBackToLive}
        routineStop={props.routineStop}
      />
    )
  }
  const empty = picker.items.length === 0
  return (
    <header className="bench-header">
      <LiveLeft bar={props} empty={empty} />
      <div className="bench-header__right">
        <button
          ref={addRef}
          type="button"
          className="bench-header__add interactive"
          aria-expanded={props.addOpen ?? false}
          aria-haspopup="dialog"
          onClick={props.onAdd}
        >
          {BENCH_COPY.add}
        </button>
        {props.overviewOnly != null && props.record.startedAt !== null && (
          <span
            className="bench-header__message-text"
            title={OVERVIEW_ONLY_WORDS[props.overviewOnly]}
          >
            {OVERVIEW_ONLY_WORDS[props.overviewOnly]}
          </span>
        )}
        {!empty && <BenchRecordButton {...props.record} />}
        <RoutineStopSlot>{props.routineStop}</RoutineStopSlot>
      </div>
    </header>
  )
}
