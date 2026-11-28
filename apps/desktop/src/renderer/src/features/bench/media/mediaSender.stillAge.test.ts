// SOLUSDEV-330 P7 review round 2: a still's real age, end to end. The sender answers `ring`
// requests from a real StillKeeper with both clocks injected: the wall clock (the sender's `now`,
// which can step) and the keeper's monotonic clock (which cannot). The server judges age on its
// own wall clock and counts each still it refuses toward closing the socket 4429.
import { beforeEach, describe, expect, it, vi } from 'vitest'
import type { VideoFrameLike } from './cameraSource'
import { MediaSender, type WebSocketLike } from './mediaSender'
import { StillKeeper } from './stillKeeper'

const MSA_REQUEST_ID = '01020304-0506-0708-090a-0b0c0d0e0f10'
const MSA_JPEG = Uint8Array.from([0xff, 0xd8, 0xff, 0xd9])
const MSA_START_MS = 1_700_000_000_000

class MsaSocket implements WebSocketLike {
  binaryType = 'blob'
  bufferedAmount = 0
  onopen: ((event: Event) => void) | null = null
  onmessage: ((event: MessageEvent) => void) | null = null
  onclose: ((event: CloseEvent) => void) | null = null
  onerror: ((event: Event) => void) | null = null
  readonly sent: (string | ArrayBuffer)[] = []
  closedWith: number | null = null

  send(data: string | ArrayBuffer): void {
    this.sent.push(data)
  }

  close(code?: number): void {
    this.closedWith = code ?? 1005
  }

  receive(frame: Record<string, unknown>): void {
    this.onmessage?.(new MessageEvent('message', { data: JSON.stringify(frame) }))
  }

  /** After the handshake: each still as `still:<index>`, each text by its type. */
  answers(): string[] {
    return this.sent.slice(2).map((item) => {
      if (typeof item !== 'string') return `still:${new Uint8Array(item)[1]}`
      return String((JSON.parse(item) as { type: string }).type)
    })
  }

  lastText(): Record<string, unknown> {
    const texts = this.sent.filter((item): item is string => typeof item === 'string')
    return JSON.parse(texts[texts.length - 1]) as Record<string, unknown>
  }
}

let wallMs: number
let monoMs: number

beforeEach(() => {
  wallMs = MSA_START_MS
  monoMs = 0
})

const msaFrame = (timestamp: number): VideoFrameLike => ({
  timestamp,
  format: 'I420',
  codedWidth: 640,
  codedHeight: 360,
  visibleRect: null,
  allocationSize: () => 0,
  copyTo: async () => [],
  close: vi.fn()
})

function msaKeeper(): StillKeeper {
  return new StillKeeper({
    monotonicMs: () => monoMs,
    createImageBitmap: async () => ({ close: () => undefined }),
    makeCanvas: () => ({
      getContext: () => ({ drawImage: () => undefined }),
      convertToBlob: async () => ({ arrayBuffer: async () => MSA_JPEG.slice().buffer })
    })
  })
}

/** An open sender over a keeper that holds one still, captured at the wall's start. */
async function msaOpen(): Promise<MsaSocket> {
  const keeper = msaKeeper()
  await keeper.feed(msaFrame(0), MSA_START_MS * 1000)
  const socket = new MsaSocket()
  const sender = new MediaSender(
    {
      open: () => socket,
      token: () => 'token-1',
      setTimer: () => () => undefined,
      now: () => wallMs
    },
    'ws://localhost:8000/ws/v1/bench/sessions/s-1/media',
    'p-1',
    keeper
  )
  sender.start({ partId: 'part-1', width: 640, height: 360, fps: 15 })
  socket.onopen?.(new Event('open'))
  socket.receive({ type: 'opened', stream_id: 'stream-1', device_id: 'usb:CAM', record: false })
  return socket
}

function askRing(socket: MsaSocket): void {
  socket.receive({
    type: 'still',
    request_id: MSA_REQUEST_ID,
    mode: 'ring',
    at_us: wallMs * 1000,
    count: 3,
    max_width: 640,
    max_height: 360
  })
}

describe('MediaSender over a StillKeeper: age on the monotonic clock', () => {
  it('a frozen camera whose wall clock steps back 10 s sends no still once 6 s pass', async () => {
    const socket = await msaOpen()
    // No frame comes, so nothing notices the step: by the wall the still looks 4 s in the future.
    wallMs -= 10_000
    wallMs += 6_000
    monoMs += 6_000
    for (let request = 0; request < 3; request += 1) {
      askRing(socket)
      wallMs += 1_000
      monoMs += 1_000
    }
    expect(socket.answers()).toEqual(['stills_sent', 'stills_sent', 'stills_sent'])
    expect(socket.lastText()).toMatchObject({ type: 'stills_sent', count: 0 })
    expect(socket.closedWith).toBeNull()
  })

  it('a wall clock stepped forward an hour leaves out a still kept 1 s ago (it sends less)', async () => {
    const socket = await msaOpen()
    monoMs += 1_000
    wallMs += 3_600_000
    askRing(socket)
    // Fresh by the monotonic clock, but the wall-clock check (the second one) leaves it out.
    expect(socket.answers()).toEqual(['stills_sent'])
    expect(socket.lastText()).toMatchObject({ count: 0 })
  })

  it('a still fresh on both clocks is sent, with the request id', async () => {
    const socket = await msaOpen()
    monoMs += 1_000
    wallMs += 1_000
    askRing(socket)
    expect(socket.answers()).toEqual(['still:0', 'stills_sent'])
    expect(socket.lastText()).toEqual({
      type: 'stills_sent',
      request_id: MSA_REQUEST_ID,
      count: 1
    })
    const sent = socket.sent.find((item): item is ArrayBuffer => typeof item !== 'string')
    expect(Array.from(new Uint8Array(sent ?? new ArrayBuffer(0)).slice(2, 18))).toEqual(
      Array.from({ length: 16 }, (_, at) => at + 1)
    )
  })
})
