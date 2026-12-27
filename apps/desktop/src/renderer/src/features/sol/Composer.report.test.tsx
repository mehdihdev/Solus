// SOLUSDEV-341: `/report` in the composer. Solus runs it; the text never goes to SOL.
import { fireEvent, render, screen } from '@testing-library/react'
import { expect, it, vi } from 'vitest'
import { Composer, type ComposerProps } from './Composer'

function composer(over: Partial<ComposerProps> = {}): {
  box: HTMLElement
  onSend: ReturnType<typeof vi.fn>
  onReport: ReturnType<typeof vi.fn>
} {
  const onSend = vi.fn()
  const onReport = vi.fn()
  render(
    <Composer
      streaming={false}
      page={false}
      projectId={null}
      regionAttached={false}
      onDismissRegion={vi.fn()}
      onSend={onSend}
      onReport={onReport}
      {...over}
    />
  )
  return { box: screen.getByRole('combobox', { name: 'Message SOL' }), onSend, onReport }
}
const type = (box: HTMLElement, value: string): boolean =>
  fireEvent.change(box, { target: { value } })

it.each(['/', '/rep', '/report', '/report for the arm'])('Enter on %j opens the report', (text) => {
  const { box, onSend, onReport } = composer()
  type(box, text)
  fireEvent.keyDown(box, { key: 'Enter' })
  expect(onReport).toHaveBeenCalledOnce()
  expect(onSend).not.toHaveBeenCalled()
  expect(box).toHaveValue('')
})

it('a click on the offered command runs it', () => {
  const { box, onReport } = composer()
  type(box, '/')
  fireEvent.mouseDown(screen.getByRole('option', { name: /\/report/ }))
  expect(onReport).toHaveBeenCalledOnce()
})

it('Escape puts the offer away, and other text goes to SOL as before', () => {
  const { box, onSend, onReport } = composer()
  type(box, '/')
  fireEvent.keyDown(box, { key: 'Escape' })
  expect(screen.queryByRole('listbox')).toBeNull()
  type(box, 'what is /report?')
  expect(screen.queryByRole('listbox')).toBeNull()
  fireEvent.keyDown(box, { key: 'Enter' })
  expect(onSend).toHaveBeenCalledWith('what is /report?', [])
  expect(onReport).not.toHaveBeenCalled()
})

it('the pill says where the command works and never sends it to SOL', () => {
  const { box, onSend } = composer({ pill: true, onReport: undefined })
  type(box, '/report')
  expect(screen.getByRole('option')).toHaveTextContent('main Solus window')
  fireEvent.keyDown(box, { key: 'Enter' })
  expect(onSend).not.toHaveBeenCalled()
  expect(box).toHaveValue('/report')
})

it('waits while SOL is replying', () => {
  const { box, onSend, onReport } = composer({ streaming: true })
  type(box, '/report')
  expect(screen.getByRole('option')).toHaveTextContent('Wait until SOL has finished')
  fireEvent.keyDown(box, { key: 'Enter' })
  expect(onReport).not.toHaveBeenCalled()
  expect(onSend).not.toHaveBeenCalled()
})
