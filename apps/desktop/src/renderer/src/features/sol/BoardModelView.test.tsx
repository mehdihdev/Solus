// SOLUSDEV-330: without WebGL the orbit viewer says so instead of failing blank.
import { render, screen } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import { BoardModelView } from './BoardModelView'

vi.mock('three', async (original) => {
  const actual = await original<typeof import('three')>()
  return {
    ...actual,
    WebGLRenderer: vi.fn(() => {
      throw new Error('No GPU')
    })
  }
})

describe('BoardModelView', () => {
  it('explains a missing graphics device', async () => {
    render(<BoardModelView model={new ArrayBuffer(20)} title="camera-adapter" resetKey={0} />)
    expect((await screen.findByRole('status')).textContent).toMatch(/3D view is unavailable/i)
  })
})
