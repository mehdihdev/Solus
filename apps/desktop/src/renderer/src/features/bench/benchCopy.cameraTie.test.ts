// SOLUSDEV-330 P5C-05 (spec 1.6; live-bench.md Appendix B): the words that say which camera is a
// camera part's own, exact. No string carries a serial number or says a camera has no part.
import { describe, expect, it } from 'vitest'
import { BENCH_COPY } from './benchCopy.constants'

const { camera, menu } = BENCH_COPY
const BCT_PORT = '3-2.1'
const BCT_LABEL = 'Desk Cam (046d:0825)'

describe('BENCH_COPY.camera: the part own camera', () => {
  it('holds the fixed strings word for word', () => {
    expect(camera.looking).toBe("Looking for this part's camera")
    expect(camera.absent).toBe("This part's camera is not plugged into this computer.")
    expect(camera.lookAgain).toBe('Look again')
    expect(camera.shared).toBe(
      "More than one camera here has this part's serial number, so Solus cannot tell which one it is. Pick it; onboarding them again ties each to its USB port."
    )
    expect(camera.cannotTell).toBe(
      "Solus cannot tell which camera on this computer is this part's. Pick it yourself."
    )
    expect(camera.noPorts).toBe(
      'This computer does not say which USB port a camera is in. Pick the camera yourself.'
    )
  })

  it('formats each line with its port and label', () => {
    expect(camera.tiedBySerial(BCT_PORT)).toBe(
      "This part's camera, found by its serial number, in USB port 3-2.1."
    )
    expect(camera.tiedByPort(BCT_PORT)).toBe(
      'This part is the camera in USB port 3-2.1. It has no serial number of its own, so keep it in that port.'
    )
    expect(camera.atPort(BCT_LABEL, BCT_PORT)).toBe(
      'This part is the camera in USB port 3-2.1. Desk Cam (046d:0825) is in that port now. Use it if it is the same camera.'
    )
    expect(camera.absentAtPort(BCT_PORT)).toBe(
      'This part is the camera in USB port 3-2.1, and no camera is plugged in there. Plug it back into that port.'
    )
    expect(camera.twins(BCT_PORT)).toBe(
      "More than one camera here has this camera's name, and Solus cannot tell which one is in USB port 3-2.1. Pick the one in that port."
    )
    expect(camera.pickedTwin('Twin (1234:5678)', BCT_PORT)).toBe(
      'Picked by you: Twin (1234:5678). This part is the camera in USB port 3-2.1; Solus cannot check which of the identical cameras you picked.'
    )
    expect(camera.numbered('Twin (1234:5678)', 2)).toBe('Twin (1234:5678) · 2')
  })
})

describe('BENCH_COPY.menu: the part own camera', () => {
  it('holds the row words and counts the cameras not tied to a visible part', () => {
    expect(menu.partCameraHere).toBe('its camera is plugged in')
    expect(menu.partCameraAtPort).toBe('a camera is in its USB port')
    expect(menu.partCameraAbsent).toBe('its camera is not plugged in')
    expect(menu.camerasUntied(1)).toBe(
      '1 camera on this computer is not tied to a part you can see.'
    )
    expect(menu.camerasUntied(2)).toBe(
      '2 cameras on this computer are not tied to a part you can see.'
    )
  })
})

describe('the part own camera words: privacy', () => {
  it('no string names a serial number or says a camera has no part', () => {
    const texts = [
      camera.looking,
      camera.absent,
      camera.lookAgain,
      camera.shared,
      camera.cannotTell,
      camera.noPorts,
      camera.tiedBySerial(BCT_PORT),
      camera.tiedByPort(BCT_PORT),
      camera.atPort(BCT_LABEL, BCT_PORT),
      camera.absentAtPort(BCT_PORT),
      camera.twins(BCT_PORT),
      camera.pickedTwin(BCT_LABEL, BCT_PORT),
      camera.numbered(BCT_LABEL, 1),
      menu.partCameraHere,
      menu.partCameraAtPort,
      menu.partCameraAbsent,
      menu.camerasUntied(1),
      menu.camerasUntied(3)
    ]
    expect(texts).toHaveLength(18)
    for (const text of texts) expect(text).not.toMatch(/serial number: |SN\d|has no part/)
  })
})
