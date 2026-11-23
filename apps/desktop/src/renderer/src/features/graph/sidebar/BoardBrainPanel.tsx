// B4 "a board as a brain" (SOLUSDEV-326 P9). A section whose data is null draws nothing. Every
// server string is a text node. Words are fixed by docs/wireflows/workspace.md.
import type { ReactNode } from 'react'
import { Button } from '../../../components/ui/Button'
import { Mono } from '../../../components/ui/Mono'
import type { BoardPanel } from '../../../lib/api/hardware'

export interface BoardBrainPanelProps {
  board: BoardPanel
  /** Reveal paths owned by the caller; a button is drawn only when its handler exists. */
  onShowInCode?: () => void
  onShowInSchematic?: () => void
}

type PinRow = NonNullable<BoardPanel['pins']>[number]
type Mismatch = NonNullable<BoardPanel['firmware_check']>['mismatches'][number]

const MONO = { fontFamily: 'var(--font-mono)', fontSize: 11 } as const
const CHIP = {
  ...MONO,
  border: '1px solid var(--bd)',
  borderRadius: 4,
  padding: '2px 8px',
  color: 'var(--tx)'
} as const

function Section({ title, children }: { title: string; children: ReactNode }): React.JSX.Element {
  return (
    <section style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
      <h3 style={{ margin: 0 }}>
        <Mono>{title}</Mono>
      </h3>
      {children}
    </section>
  )
}

const goesTo = (row: PinRow): string =>
  row.goes_to.map((g) => [g.value || g.refdes, g.detail].filter(Boolean).join(' · ')).join(', ')

function isMismatch(row: PinRow, mismatches: readonly Mismatch[]): boolean {
  return mismatches.some((m) => m.net === row.net)
}

function PinMap({ rows, bad }: { rows: PinRow[]; bad: readonly Mismatch[] }): React.JSX.Element {
  return (
    <Section title="Pin map, from the schematic">
      <table style={{ ...MONO, borderCollapse: 'collapse', width: '100%' }}>
        <thead>
          <tr style={{ color: 'var(--mut)', textAlign: 'left' }}>
            <th>Pin</th>
            <th>Net</th>
            <th>Goes to</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((row) => (
            <tr
              key={row.net}
              className={isMismatch(row, bad) ? 'board-pin-row--mismatch' : undefined}
              style={
                isMismatch(row, bad)
                  ? { background: 'color-mix(in srgb, var(--err) 8%, transparent)' }
                  : undefined
              }
            >
              <td>{row.pins.join(', ')}</td>
              <td>{row.net}</td>
              <td>{goesTo(row)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </Section>
  )
}

function Expected({
  expected,
  limits
}: Pick<BoardPanel, 'expected' | 'limits'> & {}): React.JSX.Element | null {
  if (!expected || expected.length === 0) return null
  const names = limits?.map((l) => l.quantity).join(', ')
  return (
    <Section title={`Expected parts · ${expected.length}`}>
      <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6 }}>
        {expected.map((e) => (
          <span key={e.role} style={CHIP}>
            {e.role} {e.components.join(', ')}
          </span>
        ))}
      </div>
      {names ? <span>Limits come from the design: {names}.</span> : null}
    </Section>
  )
}

function mismatchLine(m: Mismatch): string {
  return `The code reads ${m.kind} on ${String(m.code)}. The schematic routes ${m.net ?? 'it'} to ${String(m.schematic)}.`
}

function Firmware({
  check,
  onShowInCode,
  onShowInSchematic
}: Pick<BoardBrainPanelProps, 'onShowInCode' | 'onShowInSchematic'> & {
  check: NonNullable<BoardPanel['firmware_check']>
}): React.JSX.Element {
  const n = check.mismatches.length
  return (
    <Section title="Firmware check">
      <span
        style={{ ...CHIP, alignSelf: 'flex-start', borderColor: n ? 'var(--err)' : 'var(--bd)' }}
      >
        {n ? `${n} mismatch` : 'Checked, no mismatch'}
      </span>
      {check.mismatches.map((m, i) => (
        <span key={i}>{mismatchLine(m)}</span>
      ))}
      {n > 0 && (onShowInCode || onShowInSchematic) ? (
        <div style={{ display: 'flex', gap: 8 }}>
          {onShowInCode && <Button onClick={onShowInCode}>Show in code</Button>}
          {onShowInSchematic && <Button onClick={onShowInSchematic}>Show in schematic</Button>}
        </div>
      ) : null}
    </Section>
  )
}

function Hardware({ hardware }: { hardware: BoardPanel['hardware'] }): React.JSX.Element {
  const state = hardware.state
  return (
    <Section title="Hardware">
      {state === 'not_seen' ? (
        <>
          <span style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
            <span
              aria-hidden
              style={{
                width: 10,
                height: 10,
                borderRadius: '50%',
                border: '1.5px solid var(--mut)'
              }}
            />
            Not seen yet
          </span>
          <span style={{ color: 'var(--mut)' }}>
            Plug it in over USB, or power its CAN bus. SOL matches the chip to this design.
          </span>
        </>
      ) : (
        <span>{state === 'connected' ? 'Connected' : 'Last seen'}</span>
      )}
    </Section>
  )
}

export function BoardBrainPanel({
  board,
  onShowInCode,
  onShowInSchematic
}: BoardBrainPanelProps): React.JSX.Element {
  const { board: head, why, pins, firmware_check: check } = board
  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 20 }}>
      <header style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
        <h2 style={{ margin: 0, fontSize: 16 }}>{head.name}</h2>
        <div style={{ display: 'flex', gap: 6 }}>
          <span style={CHIP}>KiCad · board</span>
          <span style={{ ...CHIP, borderColor: 'var(--ee)', color: 'var(--ee)' }}>Brain</span>
        </div>
        <span style={{ ...MONO, color: 'var(--mut)' }}>
          {`${head.source} · ${head.components} components · ${head.nets} nets`}
        </span>
      </header>
      {why ? (
        <Section title="Why it is a brain">
          <span>{why}</span>
        </Section>
      ) : null}
      {pins ? <PinMap rows={pins} bad={check?.mismatches ?? []} /> : null}
      <Expected expected={board.expected} limits={board.limits} />
      {check ? (
        <Firmware check={check} onShowInCode={onShowInCode} onShowInSchematic={onShowInSchematic} />
      ) : null}
      <Hardware hardware={board.hardware} />
    </div>
  )
}
