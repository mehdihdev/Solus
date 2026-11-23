// SOLUSDEV-326 follow-up C (5a): the Hardware page's line for a routine the app stopped under.
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { beforeEach, expect, it, vi } from 'vitest'
import { api } from '../../lib/api/client'
import { InterruptedLine } from './InterruptedLine'

vi.mock('../../lib/api/client', () => ({ api: { request: vi.fn() } }))

const NOTICE = { robot_id: 'r1', robot_name: 'Arm', at: '2026-11-22T10:00:00+00:00' }
const request = vi.mocked(api.request)
const sentence = (name: string): string =>
  `Solus stopped while ${name} was moving. Its motors are still holding with torque on.`

beforeEach(() => request.mockReset())

it('says it once per robot', async () => {
  request.mockResolvedValue([NOTICE, { ...NOTICE, robot_id: 'r2', robot_name: 'Rover' }])
  render(<InterruptedLine projectId="p1" />)
  expect(await screen.findByText(sentence('Arm'))).toBeInTheDocument()
  expect(screen.getByText(sentence('Rover'))).toBeInTheDocument()
  expect(request).toHaveBeenCalledWith('/projects/p1/hardware/interrupted')
})

it('draws nothing when there is none, or when the read fails', async () => {
  request.mockResolvedValueOnce([])
  const first = render(<InterruptedLine projectId="p1" />)
  await waitFor(() => expect(request).toHaveBeenCalledTimes(1))
  expect(first.container).toBeEmptyDOMElement()
  request.mockRejectedValueOnce(new Error('500'))
  const second = render(<InterruptedLine projectId="p1" />)
  await waitFor(() => expect(request).toHaveBeenCalledTimes(2))
  expect(second.container).toBeEmptyDOMElement()
})

it('dismisses that robot only', async () => {
  request.mockResolvedValueOnce([NOTICE, { ...NOTICE, robot_id: 'r2', robot_name: 'Rover' }])
  render(<InterruptedLine projectId="p1" />)
  await screen.findByText(sentence('Arm'))
  request.mockResolvedValueOnce(undefined)
  fireEvent.click(screen.getAllByRole('button', { name: 'Dismiss' })[0])
  await waitFor(() => expect(screen.queryByText(sentence('Arm'))).toBeNull())
  expect(request).toHaveBeenCalledWith('/projects/p1/hardware/interrupted/r1', {
    method: 'DELETE'
  })
  expect(screen.getByText(sentence('Rover'))).toBeInTheDocument()
})

it('keeps the line when the dismiss fails', async () => {
  request.mockResolvedValueOnce([NOTICE])
  render(<InterruptedLine projectId="p1" />)
  await screen.findByText(sentence('Arm'))
  request.mockRejectedValueOnce(new Error('500'))
  fireEvent.click(screen.getByRole('button', { name: 'Dismiss' }))
  await waitFor(() => expect(request).toHaveBeenCalledTimes(2))
  expect(screen.getByText(sentence('Arm'))).toBeInTheDocument()
})
