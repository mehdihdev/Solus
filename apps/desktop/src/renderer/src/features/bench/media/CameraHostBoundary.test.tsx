// SOLUSDEV-330 P5b round 2, R4 ruling 5: the camera host's own silent boundary. A render error
// below it is reported once and draws nothing; a later visit (a new reset key) clears a caught
// error and draws its children again; a boundary that holds no error does nothing on a new key,
// so a healthy runner under it is never remounted.
import { render, screen } from '@testing-library/react'
import { useEffect, type JSX } from 'react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { CameraHostBoundary } from './CameraHostBoundary'

let chbThrows = true
let chbMounts = 0

function ChbFlaky(): JSX.Element {
  if (chbThrows) throw new TypeError('a malformed part')
  return <p>runner is fine</p>
}

function ChbHealthy(): JSX.Element {
  useEffect(() => {
    chbMounts += 1
  }, [])
  return <p>healthy runner</p>
}

let quiet: ReturnType<typeof vi.spyOn>
beforeEach(() => {
  chbThrows = true
  chbMounts = 0
  quiet = vi.spyOn(console, 'error').mockImplementation(() => undefined)
})
afterEach(() => quiet.mockRestore())

describe('CameraHostBoundary', () => {
  it('reports a render error once, on the bench surface, and draws nothing', () => {
    const report = vi.fn()
    const { container } = render(
      <CameraHostBoundary resetKey={1} reporter={{ report }}>
        <ChbFlaky />
      </CameraHostBoundary>
    )
    expect(container).toBeEmptyDOMElement()
    expect(report).toHaveBeenCalledTimes(1)
    expect(report).toHaveBeenCalledWith(
      expect.any(TypeError),
      expect.objectContaining({ origin: 'render', surface: 'bench' })
    )
  })

  it('a new reset key clears a caught error and draws the children again', () => {
    const report = vi.fn()
    const view = render(
      <CameraHostBoundary resetKey={1} reporter={{ report }}>
        <ChbFlaky />
      </CameraHostBoundary>
    )
    chbThrows = false
    view.rerender(
      <CameraHostBoundary resetKey={1} reporter={{ report }}>
        <ChbFlaky />
      </CameraHostBoundary>
    )
    expect(screen.queryByText('runner is fine')).toBeNull()

    view.rerender(
      <CameraHostBoundary resetKey={2} reporter={{ report }}>
        <ChbFlaky />
      </CameraHostBoundary>
    )
    expect(screen.getByText('runner is fine')).toBeInTheDocument()
    expect(report).toHaveBeenCalledTimes(1)
  })

  it('a new reset key with no error caught does not remount the children', () => {
    const view = render(
      <CameraHostBoundary resetKey={1} reporter={{ report: vi.fn() }}>
        <ChbHealthy />
      </CameraHostBoundary>
    )
    view.rerender(
      <CameraHostBoundary resetKey={2} reporter={{ report: vi.fn() }}>
        <ChbHealthy />
      </CameraHostBoundary>
    )
    expect(screen.getByText('healthy runner')).toBeInTheDocument()
    expect(chbMounts).toBe(1)
  })
})

describe('CameraHostBoundary: the key it caught at, and its owner', () => {
  // Round 3, R6 ruling 5 (finding #1): an error first thrown in the render that brings a new key
  // is held until the NEXT key: no retry in the same commit, one report.
  it('holds an error caught in the render that changed the key until the next key', () => {
    const rendered = vi.fn()
    function ChbCounted(): JSX.Element {
      rendered()
      if (chbThrows) throw new TypeError('a malformed part')
      return <p>runner is fine</p>
    }
    // The fault passes once it is reported: a retry in the same commit would draw the child.
    const report = vi.fn(() => {
      chbThrows = false
    })
    chbThrows = false
    const view = render(
      <CameraHostBoundary resetKey={1} reporter={{ report }}>
        <ChbCounted />
      </CameraHostBoundary>
    )
    chbThrows = true
    view.rerender(
      <CameraHostBoundary resetKey={2} reporter={{ report }}>
        <ChbCounted />
      </CameraHostBoundary>
    )
    const afterThrow = rendered.mock.calls.length
    expect(report).toHaveBeenCalledTimes(1)
    expect(view.container).toBeEmptyDOMElement()

    view.rerender(
      <CameraHostBoundary resetKey={2} reporter={{ report }}>
        <ChbCounted />
      </CameraHostBoundary>
    )
    expect(rendered).toHaveBeenCalledTimes(afterThrow)
    expect(view.container).toBeEmptyDOMElement()
    expect(report).toHaveBeenCalledTimes(1)

    chbThrows = false
    view.rerender(
      <CameraHostBoundary resetKey={3} reporter={{ report }}>
        <ChbCounted />
      </CameraHostBoundary>
    )
    expect(screen.getByText('runner is fine')).toBeInTheDocument()
  })

  // Round 3, R6 ruling 6 (findings #2, #9): the boundary tells its owner of each error it catches.
  it('calls onCaught once per caught error, and not for a healthy child', () => {
    const onCaught = vi.fn()
    const view = render(
      <CameraHostBoundary resetKey={1} reporter={{ report: vi.fn() }} onCaught={onCaught}>
        <ChbFlaky />
      </CameraHostBoundary>
    )
    expect(onCaught).toHaveBeenCalledTimes(1)

    chbThrows = false
    view.rerender(
      <CameraHostBoundary resetKey={2} reporter={{ report: vi.fn() }} onCaught={onCaught}>
        <ChbFlaky />
      </CameraHostBoundary>
    )
    expect(screen.getByText('runner is fine')).toBeInTheDocument()
    expect(onCaught).toHaveBeenCalledTimes(1)
  })
})
