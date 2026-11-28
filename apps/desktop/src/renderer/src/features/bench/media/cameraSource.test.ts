// SOLUSDEV-330 P5-09: the camera on this computer (1.13). Every browser API is a fake here:
// the media devices, the track, the frame reader, the frames, the bitmap and the canvas.
import { describe, expect, it, vi } from 'vitest'
import {
  CAMERA_FPS,
  CAMERA_HEIGHT,
  CAMERA_WIDTH,
  cameraConstraints,
  centreLuma,
  frameThumbnail,
  listCameras,
  openCamera,
  rgbaLuma,
  type MediaDeviceInfoLike,
  type MediaDevicesLike,
  type PlaneLayoutLike,
  type RectLike,
  type VideoFrameLike
} from './cameraSource'

interface FakeTrack {
  kind: string
  label: string
  stop: ReturnType<typeof vi.fn>
  getSettings: () => MediaTrackSettings
}

function fakeTrack(settings: MediaTrackSettings = {}): FakeTrack {
  return { kind: 'video', label: 'USB camera', stop: vi.fn(), getSettings: () => settings }
}

function fakeStream(tracks: FakeTrack[]): MediaStream {
  return {
    getVideoTracks: () => tracks.filter((track) => track.kind === 'video'),
    getTracks: () => tracks
  } as unknown as MediaStream
}

function fakeMedia(
  devices: MediaDeviceInfoLike[] = [],
  stream: MediaStream = fakeStream([fakeTrack()])
): MediaDevicesLike & { getUserMedia: ReturnType<typeof vi.fn> } {
  return {
    enumerateDevices: vi.fn(async () => devices),
    getUserMedia: vi.fn(async () => stream)
  }
}

const device = (kind: string, deviceId: string): MediaDeviceInfoLike => ({
  kind,
  deviceId,
  label: `${kind} ${deviceId}`
})

/** A frame whose pixels are given per format; copyTo honours the rect. */
function fakeFrame(options: {
  format: string | null
  width: number
  height: number
  pixel: (x: number, y: number) => number[]
}): VideoFrameLike & { close: ReturnType<typeof vi.fn> } {
  const bytesPerPixel = options.format?.startsWith('I') || options.format === 'NV12' ? 1 : 4
  const copied = (rect: RectLike): Uint8Array => {
    const out: number[] = []
    for (let y = rect.y; y < rect.y + rect.height; y += 1)
      for (let x = rect.x; x < rect.x + rect.width; x += 1)
        out.push(...options.pixel(x, y).slice(0, bytesPerPixel))
    return Uint8Array.from(out)
  }
  const whole = { x: 0, y: 0, width: options.width, height: options.height }
  return {
    timestamp: 0,
    format: options.format,
    codedWidth: options.width,
    codedHeight: options.height,
    visibleRect: whole,
    allocationSize: (init) => copied(init?.rect ?? whole).length + 8,
    copyTo: async (destination, init) => {
      const rect = init?.rect ?? whole
      const bytes = copied(rect)
      destination.set(bytes, 8)
      const layout: PlaneLayoutLike = { offset: 8, stride: rect.width * bytesPerPixel }
      return [layout]
    },
    close: vi.fn()
  }
}

describe('cameraConstraints', () => {
  it('asks for video only, the exact device and the 640 x 360 caps', () => {
    expect(cameraConstraints('cam-1')).toEqual({
      audio: false,
      video: {
        deviceId: { exact: 'cam-1' },
        width: { ideal: 640, max: 640 },
        height: { ideal: 360, max: 360 },
        frameRate: { ideal: 15, max: 30 },
        resizeMode: 'crop-and-scale'
      }
    })
    expect([CAMERA_WIDTH, CAMERA_HEIGHT, CAMERA_FPS]).toEqual([640, 360, 15])
  })
})

describe('listCameras', () => {
  it('keeps video inputs only', async () => {
    const media = fakeMedia([
      device('audioinput', 'mic'),
      device('videoinput', 'cam-1'),
      device('audiooutput', 'spk'),
      device('videoinput', 'cam-2')
    ])
    expect(await listCameras(media)).toEqual([
      { deviceId: 'cam-1', label: 'videoinput cam-1' },
      { deviceId: 'cam-2', label: 'videoinput cam-2' }
    ])
  })

  it('lists at most 16', async () => {
    const devices = Array.from({ length: 20 }, (_, index) => device('videoinput', `cam-${index}`))
    const cameras = await listCameras(fakeMedia(devices))
    expect(cameras).toHaveLength(16)
    expect(cameras[15].deviceId).toBe('cam-15')
  })
})

describe('openCamera', () => {
  it('opens the exact device with the constraints', async () => {
    const media = fakeMedia()
    await openCamera(media, 'cam-1', () => new ReadableStream())
    expect(media.getUserMedia).toHaveBeenCalledWith(cameraConstraints('cam-1'))
  })

  it('reads the track settings, else the asked size', async () => {
    const sized = fakeMedia([], fakeStream([fakeTrack({ width: 320, height: 180, frameRate: 30 })]))
    const source = await openCamera(sized, 'cam-1', () => new ReadableStream())
    expect(source.settings()).toEqual({ width: 320, height: 180, fps: 30 })
    const bare = await openCamera(fakeMedia(), 'cam-1', () => new ReadableStream())
    expect(bare.settings()).toEqual({ width: 640, height: 360, fps: 15 })
  })

  it('stop stops the track', async () => {
    const track = fakeTrack()
    const source = await openCamera(fakeMedia([], fakeStream([track])), 'cam-1', () => {
      return new ReadableStream()
    })
    source.stop()
    source.stop()
    expect(track.stop).toHaveBeenCalledTimes(1)
  })

  it('a stream with no video track is stopped and refused', async () => {
    const audio = { ...fakeTrack(), kind: 'audio' }
    const media = fakeMedia([], fakeStream([audio]))
    await expect(openCamera(media, 'cam-1', () => new ReadableStream())).rejects.toThrow(
      'no video track'
    )
    expect(audio.stop).toHaveBeenCalled()
  })
})

describe('openCamera: frames', () => {
  it('frames yields what the reader gives and ends after stop', async () => {
    const frames = [1, 2, 3].map(() =>
      fakeFrame({ format: 'I420', width: 2, height: 2, pixel: () => [0] })
    )
    let push: ((frame: VideoFrameLike) => void) | null = null
    const readable = new ReadableStream<VideoFrameLike>({
      start(controller) {
        push = (frame) => controller.enqueue(frame)
      }
    })
    const source = await openCamera(fakeMedia(), 'cam-1', () => readable)
    const seen: VideoFrameLike[] = []
    push!(frames[0])
    push!(frames[1])
    const loop = (async () => {
      for await (const frame of source.frames()) {
        seen.push(frame)
        if (seen.length === 2) source.stop()
      }
    })()
    await loop
    expect(seen).toEqual([frames[0], frames[1]])
  })

  it('frames ends when the reader is done', async () => {
    const frame = fakeFrame({ format: 'I420', width: 2, height: 2, pixel: () => [0] })
    const readable = new ReadableStream<VideoFrameLike>({
      start(controller) {
        controller.enqueue(frame)
        controller.close()
      }
    })
    const source = await openCamera(fakeMedia(), 'cam-1', () => readable)
    const seen: VideoFrameLike[] = []
    for await (const each of source.frames()) seen.push(each)
    expect(seen).toEqual([frame])
  })

  it('a frame read after stop is closed and not yielded', async () => {
    const frame = fakeFrame({ format: 'I420', width: 2, height: 2, pixel: () => [0] })
    let release: (() => void) | null = null
    const cancel = vi.fn(async () => undefined)
    const reader = {
      read: () =>
        new Promise<ReadableStreamReadResult<VideoFrameLike>>((resolve) => {
          release = () => resolve({ done: false, value: frame })
        }),
      cancel
    }
    const source = await openCamera(fakeMedia(), 'cam-1', () => ({ getReader: () => reader }))
    const seen: VideoFrameLike[] = []
    const loop = (async () => {
      for await (const each of source.frames()) seen.push(each)
    })()
    await vi.waitFor(() => expect(release).not.toBeNull())
    source.stop()
    release!()
    await loop
    expect(seen).toEqual([])
    expect(frame.close).toHaveBeenCalled()
    expect(cancel).toHaveBeenCalled()
  })

  it('frames is read once: a second iteration yields nothing', async () => {
    const readable = new ReadableStream<VideoFrameLike>({
      start(controller) {
        controller.close()
      }
    })
    const source = await openCamera(fakeMedia(), 'cam-1', () => readable)
    for await (const each of source.frames()) expect(each).toBeUndefined()
    const again: VideoFrameLike[] = []
    for await (const each of source.frames()) again.push(each)
    expect(again).toEqual([])
  })
})

describe('centreLuma', () => {
  it('reads the Y plane of an I420 frame, the 64 x 64 centre crop', async () => {
    const frame = fakeFrame({
      format: 'I420',
      width: 640,
      height: 360,
      pixel: (x, y) => [x >= 288 && x < 352 && y >= 148 && y < 212 ? 200 : 10]
    })
    const luma = await centreLuma(frame)
    expect(luma).toHaveLength(64 * 64)
    expect(luma?.every((value) => value === 200)).toBe(true)
  })

  it('reads the Y plane of NV12 and I420A frames', async () => {
    for (const format of ['NV12', 'I420A']) {
      const frame = fakeFrame({ format, width: 64, height: 64, pixel: (x) => [x] })
      const luma = await centreLuma(frame)
      expect(luma?.[0]).toBe(0)
      expect(luma?.[63]).toBe(63)
    }
  })

  it('computes BT.601 luma of RGBA and RGBX frames', async () => {
    for (const format of ['RGBA', 'RGBX']) {
      const frame = fakeFrame({ format, width: 64, height: 64, pixel: () => [255, 0, 0, 255] })
      const luma = await centreLuma(frame)
      expect(luma?.[0]).toBe(76)
    }
  })

  it('computes BT.601 luma of BGRA and BGRX frames', async () => {
    for (const format of ['BGRA', 'BGRX']) {
      const frame = fakeFrame({ format, width: 64, height: 64, pixel: () => [255, 0, 0, 255] })
      const luma = await centreLuma(frame)
      expect(luma?.[0]).toBe(29)
    }
  })

  it('a frame smaller than the crop reads what it has', async () => {
    const frame = fakeFrame({ format: 'I420', width: 32, height: 16, pixel: () => [7] })
    const luma = await centreLuma(frame)
    expect(luma).toHaveLength(32 * 16)
  })

  it('an unknown or absent format reads null', async () => {
    for (const format of ['I444', null]) {
      const frame = fakeFrame({ format, width: 64, height: 64, pixel: () => [1, 1, 1, 1] })
      expect(await centreLuma(frame)).toBeNull()
    }
  })
})

describe('rgbaLuma', () => {
  it('gives one BT.601 luma byte per RGBA pixel', () => {
    const rgba = Uint8ClampedArray.from([255, 255, 255, 255, 0, 0, 255, 255])
    expect(Array.from(rgbaLuma(rgba))).toEqual([255, 29])
  })
})

describe('frameThumbnail', () => {
  it('draws a 64 x 36 bitmap of the frame on a 64 x 36 canvas and closes the bitmap', async () => {
    const bitmap = { close: vi.fn() }
    const pixels = new Uint8ClampedArray(64 * 36 * 4).fill(9)
    const context = {
      drawImage: vi.fn(),
      getImageData: vi.fn(() => ({ data: pixels }))
    }
    const deps = {
      createImageBitmap: vi.fn(async () => bitmap),
      makeCanvas: vi.fn(() => ({ getContext: () => context }))
    }
    const frame = fakeFrame({ format: 'I420', width: 2, height: 2, pixel: () => [0] })
    const thumbnail = await frameThumbnail(frame, deps)
    expect(deps.createImageBitmap).toHaveBeenCalledWith(frame, {
      resizeWidth: 64,
      resizeHeight: 36
    })
    expect(deps.makeCanvas).toHaveBeenCalledWith(64, 36)
    expect(context.drawImage).toHaveBeenCalledWith(bitmap, 0, 0)
    expect(context.getImageData).toHaveBeenCalledWith(0, 0, 64, 36)
    expect(thumbnail).toBe(pixels)
    expect(bitmap.close).toHaveBeenCalled()
  })

  it('a canvas with no 2D context still closes the bitmap and throws', async () => {
    const bitmap = { close: vi.fn() }
    const deps = {
      createImageBitmap: async () => bitmap,
      makeCanvas: () => ({ getContext: () => null })
    }
    const frame = fakeFrame({ format: 'I420', width: 2, height: 2, pixel: () => [0] })
    await expect(frameThumbnail(frame, deps)).rejects.toThrow('2D context')
    expect(bitmap.close).toHaveBeenCalled()
  })
})
