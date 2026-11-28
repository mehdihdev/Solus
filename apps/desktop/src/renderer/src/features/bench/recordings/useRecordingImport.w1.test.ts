// SOLUSDEV-330 W1 ruling 2: the desktop refuses a file over 512 MiB before it sends anything, so a
// coded 413 that does arrive is the server's own (a body longer than it said, or its size line):
// it says the server's sentence in the header's slot, never the chip's "larger than" line.
import { act, renderHook } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { ApiClient } from '../../../lib/api/client'
import { useWorkspaceStore } from '../../../store/workspaceStore'
import { useRecordingImport } from './useRecordingImport'

const PROJECT = 'p1'

class UploadXhrStub {
  status = 0
  responseText = ''
  upload: { onprogress: ((event: ProgressEvent) => void) | null } = { onprogress: null }
  onload: (() => void) | null = null
  onerror: (() => void) | null = null
  onabort: (() => void) | null = null
  readonly open = (): void => undefined
  readonly setRequestHeader = (): void => undefined
  readonly send = (): void => undefined
  abort(): void {
    this.onabort?.()
  }
  answer(status: number, body: unknown): void {
    this.status = status
    this.responseText = JSON.stringify(body)
    this.onload?.()
  }
}

let xhrs: UploadXhrStub[]
const client: ApiClient = { request: vi.fn(), requestPage: vi.fn() }
const createXhr = vi.fn(() => {
  const xhr = new UploadXhrStub()
  xhrs = [...xhrs, xhr]
  return xhr as unknown as XMLHttpRequest
})
const transport = { createXhr, getToken: async () => 'tok', baseUrl: 'http://api.test/api/v1/' }

const flush = async (): Promise<void> => {
  await act(async () => {
    await vi.advanceTimersByTimeAsync(0)
  })
}

beforeEach(() => {
  vi.useFakeTimers()
  xhrs = []
  createXhr.mockClear()
  useWorkspaceStore.setState({ linked: true, project: { id: PROJECT, name: 'Rover' } })
})
afterEach(() => {
  vi.useRealTimers()
})

describe("useRecordingImport: a server 413 says the server's sentence", () => {
  it.each(['The upload is longer than it said.', 'Solus opens a recording of at most 512 MiB.'])(
    'shows "%s" in the header slot and no failed chip',
    async (sentence) => {
      const view = renderHook(() =>
        useRecordingImport({
          projectId: PROJECT,
          onDone: vi.fn(),
          onImported: vi.fn(),
          deps: { transport, client }
        })
      )
      act(() => view.result.current.pick(new File([new Uint8Array(64)], 'arm.mcap')))
      await flush()
      act(() => xhrs[0].answer(413, { error: { code: 'payload_too_large', message: sentence } }))
      await flush()
      expect(view.result.current.error).toBe(sentence)
      expect(view.result.current.chip).toBeNull()
      view.unmount()
    }
  )
})
