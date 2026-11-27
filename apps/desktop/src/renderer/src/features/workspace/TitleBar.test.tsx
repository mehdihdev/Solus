// SOLUSDEV-235 — the window title row: a drag region that hosts the project pill.
import { describe, it, expect, afterEach } from 'vitest'
import { render, screen } from '@testing-library/react'
import { TitleBar } from './TitleBar'
import { controlsPadding } from './windowControls'

const w = window as unknown as { solus?: { platform?: string } }

afterEach(() => {
  delete w.solus
})

describe('TitleBar', () => {
  it('renders its slot inside a draggable region', () => {
    render(
      <TitleBar>
        <span>Rover MK3</span>
      </TitleBar>
    )
    expect(screen.getByText('Rover MK3')).toBeInTheDocument()
    expect(screen.getByTestId('title-bar')).toHaveClass('app-drag')
  })

  it('insets for the macOS traffic lights only under Electron on darwin', () => {
    const { unmount } = render(<TitleBar>x</TitleBar>)
    expect(screen.getByTestId('title-bar')).toHaveAttribute('data-inset', 'none')
    unmount()
    w.solus = { platform: 'darwin' }
    render(<TitleBar>x</TitleBar>)
    expect(screen.getByTestId('title-bar')).toHaveAttribute('data-inset', 'mac')
  })

  it('leaves room on the right for the Windows caption buttons under Electron on win32', () => {
    w.solus = { platform: 'win32' }
    render(<TitleBar>x</TitleBar>)
    const bar = screen.getByTestId('title-bar')
    expect(bar).toHaveAttribute('data-inset', 'win')
    expect(bar).toHaveStyle({ paddingLeft: '14px', paddingRight: '152px' })
  })
})

describe('controlsPadding', () => {
  it('clears the lights on the left on macOS and the caption buttons on the right on Windows', () => {
    expect(controlsPadding('mac', 20)).toEqual({ paddingLeft: 84, paddingRight: 20 })
    expect(controlsPadding('win', 20)).toEqual({ paddingLeft: 20, paddingRight: 152 })
    expect(controlsPadding('none', 20)).toEqual({ paddingLeft: 20, paddingRight: 20 })
  })
})
