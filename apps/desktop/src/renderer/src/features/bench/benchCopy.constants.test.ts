// SOLUSDEV-330 P3 review (entry 6): the delay word of a Topology row (live-bench.md §6). The
// server sends `delay_ms` signed: the transport delay plus the device's clock skew
// (bench-sessions.md §7), so a device clock ahead of the host gives a negative value.
import { describe, expect, it } from 'vitest'
import { BENCH_COPY } from './benchCopy.constants'

const { ahead, delay, health } = BENCH_COPY.topology

describe('BENCH_COPY.topology.delay', () => {
  it('reads a positive delay in ms under 1 s and in s from 1 s', () => {
    expect(delay(0.4)).toBe('<1 ms delay')
    expect(delay(2)).toBe('2 ms delay')
    expect(delay(3200)).toBe('3.2 s delay')
  })

  it('reads a delay at or below -1 ms as the clock ahead by its magnitude', () => {
    expect(delay(-298)).toBe('clock ahead 298 ms')
    expect(delay(-1)).toBe('clock ahead 1 ms')
    expect(delay(-3200)).toBe('clock ahead 3.2 s')
    expect(ahead(298)).toBe('clock ahead 298 ms')
  })

  it('reads a delay between -1 and 1 ms as under 1 ms', () => {
    expect(delay(-0.4)).toBe('<1 ms delay')
    expect(delay(-0.999)).toBe('<1 ms delay')
    expect(delay(0)).toBe('<1 ms delay')
  })

  it('ends the health line with the clock ahead word', () => {
    expect(health('serial', 50, 0, 0, -298)).toBe('serial · 50 Hz · 0 dropped · clock ahead 298 ms')
  })
})

// SOLUSDEV-330 P3 review round 2 (entry 10, ruling D2.1): on a link whose clock state is `host`
// the host stamps both times, so a negative delay is the axis and the wall clock disagreeing by
// under 1 s, not a device clock ahead: it reads `<1 ms delay`.
describe('BENCH_COPY.topology.delay on a host-stamped link', () => {
  it('reads any delay below 1 ms, negative ones included, as under 1 ms', () => {
    expect(delay(-300, true)).toBe('<1 ms delay')
    expect(delay(-1, true)).toBe('<1 ms delay')
    expect(delay(-0.4, true)).toBe('<1 ms delay')
    expect(health('serial', 50, 0, 0, -300, true)).toBe('serial · 50 Hz · 0 dropped · <1 ms delay')
  })

  it('reads a positive delay as on any other link', () => {
    expect(delay(2, true)).toBe('2 ms delay')
    expect(delay(3200, true)).toBe('3.2 s delay')
  })

  it('keeps clock ahead for a link whose clock is not host', () => {
    expect(delay(-298, false)).toBe('clock ahead 298 ms')
    expect(health('serial', 50, 0, 0, -298, false)).toBe(
      'serial · 50 Hz · 0 dropped · clock ahead 298 ms'
    )
  })
})

// SOLUSDEV-330 P4-10: the session view's words (spec 1.15; live-bench.md Appendix B), exact.
const SESSION_FIXED = {
  replay: 'Replay',
  pause: 'Pause',
  whatHappened: 'What happened',
  writtenBySol: 'written by SOL',
  writing: 'SOL is writing this.',
  writeFailed: 'SOL could not write this.',
  writeAgain: 'Write it again',
  trimmed: 'Some lines are about parts you cannot see, so they are left out.',
  clickToJump: 'click one to jump',
  noFindings: 'No findings',
  beforeRecording: 'before the recording',
  timeNotRecorded: 'time not recorded',
  onlyBecause: 'ONLY BECAUSE AN EARLIER SESSION EXISTS',
  showWhatChanged: 'Show what changed',
  whatChanged: 'What changed',
  tryNext: 'What to try next',
  timeline: 'Timeline',
  timelineSub: 'every part, in its own kind of data',
  hint: 'Click a finding to jump to its moment. Open a row to see more of that part.',
  unmapped: 'Not mapped to a part',
  overviewOnly: 'Recorded as an overview only: the project holds 20 GiB of recordings.',
  recordingOverviewOnly: 'Recording an overview only: the project holds 20 GiB of recordings.',
  spoolUnavailable:
    "Recorded as an overview only: this computer's recording folder was not available.",
  recordingSpoolUnavailable: "Full rate is off: this computer's recording folder is not available.",
  recordingOverviewOnlyUnstated: 'Recording an overview only.',
  downloadRecording: 'Download recording (MCAP)',
  downloadManifest: 'Download session file',
  downloadFailed: 'The file could not be downloaded.',
  drivenByRecording: 'Driven by the recording'
}
const SESSION_FORMATTERS = [
  'line',
  'findings',
  'onward',
  'group',
  'gap',
  'capStopped',
  'interruptedStopped',
  'videoStopped',
  'videoGap',
  'videoGapShared'
]

describe('BENCH_COPY.session', () => {
  const session = BENCH_COPY.session

  it('holds the fixed strings word for word', () => {
    expect(session).toMatchObject(SESSION_FIXED)
  })

  it('has exactly the keys of the spec', () => {
    const keys = [...Object.keys(SESSION_FIXED), ...SESSION_FORMATTERS].sort()
    expect(Object.keys(session).sort()).toEqual(keys)
  })

  it('formats the session line, the findings title, a group and the recording lines', () => {
    expect(session.line('today 14:05', '3 min 42 s', '14 parts')).toBe(
      'Session · today 14:05 · 3 min 42 s · 14 parts'
    )
    expect(session.findings(3)).toBe('Findings · 3')
    expect(session.onward('02:14.3')).toBe('02:14.3 onward')
    expect(session.group('Arm', 6, 'parts')).toBe('Arm · 6 parts')
    expect(session.gap(120)).toBe('120 samples not recorded at full rate')
    expect(session.capStopped('04:10.0')).toBe(
      'Full-rate recording stopped at 04:10.0: the session reached 512 MiB.'
    )
    expect(session.interruptedStopped('01:00.0')).toBe(
      'Full-rate recording stopped at 01:00.0: the API recording it stopped, so nothing after that was saved at full rate.'
    )
  })

  // P5 review entry 21: a video gap of a run with several cameras names none of them.
  it("formats the run's video gap, plural and singular", () => {
    expect(session.videoGapShared(42)).toBe(
      '42 video frames were not recorded here, on one of the cameras.'
    )
    expect(session.videoGapShared(1)).toBe(
      '1 video frame was not recorded here, on one of the cameras.'
    )
  })
})

describe('the local carrier word (P5-04)', () => {
  it('prints the carrier local as this computer and leaves every other carrier as it was', () => {
    expect(health('local', 5, 0)).toBe('this computer · 5 Hz · 0 dropped')
    expect(health('serial', 5, 0)).toBe('serial · 5 Hz · 0 dropped')
    expect(health('udp', 5, 0)).toBe('udp · 5 Hz · 0 dropped')
    expect(health(null, 5, 0)).toBe('5 Hz · 0 dropped')
  })

  it('names the three new window kinds', () => {
    expect(BENCH_COPY.window.kinds).toMatchObject({
      camera: 'camera',
      cameras: 'cameras',
      lidar: 'lidar'
    })
  })

  it('names the twin window kind by its meta word (SOLUSDEV-330 P8-13)', () => {
    expect(BENCH_COPY.window.kinds.twin).toBe('workspace')
  })
})

// SOLUSDEV-330 P5-10: the lidar window's words (spec 1.14), exact.
describe('BENCH_COPY.lidar', () => {
  const { lidar } = BENCH_COPY

  it('holds the fixed strings word for word and has exactly its five keys', () => {
    expect(lidar.noScan).toBe('No scan yet. Scans arrive from recordings and robot topics.')
    expect(lidar.noScanAtPlayhead).toBe('No scan at the playhead yet.')
    expect(lidar.noPoints).toBe('This computer cannot draw the point cloud.')
    expect(Object.keys(lidar).sort()).toEqual([
      'closest',
      'footer',
      'noPoints',
      'noScan',
      'noScanAtPlayhead'
    ])
  })

  it('formats the closest object in metres without float noise', () => {
    expect(lidar.closest(0.4)).toBe('closest object 0.4 m')
    expect(lidar.closest(0.1 + 0.2)).toBe('closest object 0.3 m')
    expect(lidar.closest(12)).toBe('closest object 12 m')
  })

  it('formats the footer with the scan rate and the point count', () => {
    expect(lidar.footer(10, 360)).toBe('10 Hz · 360 points')
    expect(lidar.footer(2.5, 1200)).toBe('2.5 Hz · 1200 points')
  })

  it('leaves the rate out of the footer when it is not known yet', () => {
    expect(lidar.footer(null, 360)).toBe('360 points')
  })
})

// SOLUSDEV-330 P5-12: the camera window's words (spec 1.14), exact.
const CAMERA_FIXED = {
  pickTitle: 'Pick the camera on this computer',
  pickButton: 'Use this camera',
  noCamera: 'No camera is connected to this computer.',
  change: 'Change camera',
  opening: 'Opening the camera',
  failed: 'Solus could not open the camera. Another app may be using it.',
  // Ruling D4.3: a camera that stopped mid-stream has its own line.
  ended:
    'The camera stopped. Check that it is still connected, then take it off the bench and add it again.',
  encoderFailed: 'Video is not being recorded: the encoder stopped. The measures go on.',
  reconnecting: 'Reconnecting this camera to Solus.',
  linkFailed: 'This camera is not reaching Solus. Take it off the bench and add it again.',
  recordedVideo: 'recorded video',
  videoUnavailable: 'The recorded video could not be read.',
  setLimits: 'Set limits',
  save: 'Save',
  cancel: 'Cancel',
  limitLabels: {
    frame_rate_min_hz: 'Lowest frame rate (Hz)',
    brightness_min_pct: 'Darkest picture (%)',
    brightness_max_pct: 'Brightest picture (%)',
    closest_range_min_m: 'Closest object (m)'
  },
  saved: 'Saved. The checks use it now.',
  conflict: "The part's settings changed meanwhile. Open them again.",
  refused: 'The limit could not be saved.'
}

describe('BENCH_COPY.camera', () => {
  const { camera } = BENCH_COPY

  it('holds the fixed strings word for word and has exactly the keys of the spec', () => {
    expect(camera).toMatchObject(CAMERA_FIXED)
    const keys = [
      ...Object.keys(CAMERA_FIXED),
      ...['picked', 'footer', 'group', 'onAway', 'looking', 'tiedBySerial', 'tiedByPort', 'atPort'],
      ...['absent', 'absentAtPort', 'lookAgain', 'twins', 'pickedTwin', 'shared', 'cannotTell'],
      ...['noPorts', 'numbered']
    ].sort()
    expect(Object.keys(camera).sort()).toEqual(keys)
  })

  // SOLUSDEV-330 P5B-07 (spec 1.5, decision 32): the rail's words while cameras run off the page.
  it('says how many cameras are on off the page, one and several', () => {
    expect(camera.onAway(1)).toBe('1 camera on: its session is recording')
    expect(camera.onAway(2)).toBe('2 cameras on: their sessions are recording')
    expect(camera.onAway(3)).toBe('3 cameras on: their sessions are recording')
  })

  // Ruling D4.5: a recorded camera's take-off line.
  it('formats the take-off line of a recorded camera, the name as given', () => {
    expect(BENCH_COPY.takeOff.cameraRecorded('head cam')).toBe(
      'head cam is being recorded. Taking it off the bench stops its video in this recording.'
    )
  })

  it('formats the picked line and the group title', () => {
    expect(camera.picked('USB camera')).toBe(
      'Picked by you: USB camera. Two cameras of the same model can swap after you replug them.'
    )
    expect(camera.group(2)).toBe('Cameras · 2')
  })

  it('formats the footer without float noise', () => {
    expect(camera.footer(15, 640, 360, 200)).toBe('15 fps · 640 x 360 · 0.2 s behind')
    expect(camera.footer(14.6, 640, 360, 300)).toBe('15 fps · 640 x 360 · 0.3 s behind')
    expect(camera.footer(15, 640, 360, 1250)).toBe('15 fps · 640 x 360 · 1.3 s behind')
  })

  it('leaves the unknown parts out of the footer', () => {
    expect(camera.footer(null, 640, 360, null)).toBe('640 x 360')
    expect(camera.footer(15, null, null, 0)).toBe('15 fps · 0 s behind')
    expect(camera.footer(null, null, null, null)).toBe('')
  })
})

// SOLUSDEV-330 P5-14: a camera part's add-menu words (live-bench.md §7, Appendix B), and the
// picker's "later update" lines gone now that camera and lidar parts have their windows.
describe('BENCH_COPY.menu: a camera part', () => {
  it('reads whether this computer has a camera, word for word', () => {
    expect(BENCH_COPY.menu.cameraHere).toBe('a camera is on this computer')
    expect(BENCH_COPY.menu.noCameraHere).toBe('no camera on this computer')
  })

  it('says how many cameras a start takes when a root has more', () => {
    expect(BENCH_COPY.menu.tooManyCameras(8)).toBe(
      'Solus starts at most 8 cameras of one robot at a time. Pick fewer cameras.'
    )
  })

  it('has no picker line for camera or lidar parts any more', () => {
    expect(Object.keys(BENCH_COPY.picker)).not.toContain('camera')
    expect(Object.keys(BENCH_COPY.picker)).not.toContain('lidar')
  })
})

// SOLUSDEV-330 P9-17 (live-bench.md §7, spec 1.13): the Simulation row is an action row that only
// opens the Workspace's Simulation node.
describe('BENCH_COPY.menu.sim: the Simulation row', () => {
  it('reads the row word for word, with its own Open and no later-update tail', () => {
    expect(BENCH_COPY.menu.sim).toEqual({
      title: 'Simulation scenes and tests',
      sub: 'They are added from the Simulation node.',
      open: 'Open'
    })
    expect(BENCH_COPY.menu.sim.title).not.toContain('coming in a later update')
  })
})

// SOLUSDEV-330 P8-16 (live-bench.md §7, Appendix B): the CAD rows' words are the twin's copy
// (`TWIN_COPY.menuRow`); the P2 CAD note row and the scene row leave the menu with their words.
describe('BENCH_COPY.menu: the CAD note and scene rows are gone', () => {
  it('has neither the CAD note key nor the scene key', () => {
    expect(Object.keys(BENCH_COPY.menu)).not.toContain('cad')
    expect(Object.keys(BENCH_COPY.menu)).not.toContain('scene')
    const words = JSON.stringify(BENCH_COPY.menu)
    expect(words).not.toContain('coming in a later update')
    expect(words).not.toContain('Scene model (URDF or MJCF)')
  })
})

// SOLUSDEV-330 P5-16: a recorded session's video lines (spec 1.14 `session`, 1.15 RV4).
describe("BENCH_COPY.session: the run's video", () => {
  it('says when the video stopped and how many frames a gap holds, word for word', () => {
    expect(BENCH_COPY.session.videoStopped('04:10.0')).toBe('Video stopped at 04:10.0.')
    expect(BENCH_COPY.session.videoGap(42)).toBe('42 video frames not recorded')
  })
})

// SOLUSDEV-330 P5B-09: the Data check's one quiet line (spec 1.2, decision 33).
describe('BENCH_COPY.datacheck: the rules set aside', () => {
  it('says actuator checks do not apply to cameras, and to lidars, word for word', () => {
    expect(BENCH_COPY.datacheck.setAsideCamera).toBe("Actuator checks don't apply to cameras.")
    expect(BENCH_COPY.datacheck.setAsideLidar).toBe("Actuator checks don't apply to lidars.")
  })
})

// SOLUSDEV-330 P5B-05: the header's stale session list line (spec 1.4, decision 35).
describe('BENCH_COPY.header: the stale session list', () => {
  it('counts from the last good read, in seconds and past a minute in the duration words', () => {
    expect(BENCH_COPY.header.stale(12_000)).toBe('Reconnecting · last update 12 s ago')
    expect(BENCH_COPY.header.stale(180_000)).toBe('Reconnecting · last update 3 min ago')
    expect(BENCH_COPY.header.stale(-5)).toBe('Reconnecting · last update 0 s ago')
  })

  it('speaks fixed words, so a screen reader is not told the count every second', () => {
    expect(BENCH_COPY.header.staleSpoken).toBe('Reconnecting. The bench shows its last update.')
  })
})

// SOLUSDEV-330 P6-21: a recording opened from a file (spec 1.19 "Copy"), word for word.
describe('BENCH_COPY.recording: the menu row, the chip and the refusals', () => {
  const copy = BENCH_COPY.recording

  it('reads the add menu row and the upload chip', () => {
    expect(copy.menuRow).toEqual({
      title: 'MCAP file or ROS bag',
      sub: 'Open a recording from a file. A recording never creates a part.',
      open: 'Open'
    })
    expect(copy.chip.uploading('arm.mcap', 42)).toBe('arm.mcap · uploading 42%')
    expect(copy.chip.reading('arm.mcap')).toBe('arm.mcap · reading topics')
    expect(copy.chip.judging('arm.mcap')).toBe('arm.mcap · checking')
    expect(copy.chip.cancel).toBe('Cancel')
    expect(copy.chip.retry).toBe('Retry')
  })

  it("reads the client's refusals and one line for each of the server's reasons", () => {
    expect(copy.refused).toEqual({
      empty: 'This file is empty.',
      tooLarge: 'This file is larger than 512 MiB, the most Solus opens.',
      notABag: 'Solus opens an MCAP file (.mcap) or a ROS 2 bag file (.db3).'
    })
    expect(copy.failed).toEqual({
      not_a_recording: 'This file is not an MCAP file or a ROS 2 bag.',
      too_large: 'This file is larger than 512 MiB, the most Solus opens.',
      short_body: 'The upload ended early. Try again.',
      unreadable: 'Solus could not read this file. It may be damaged or cut short.',
      unsupported:
        'This file uses a compression or encoding Solus does not read yet. Record it without file compression, or as MCAP.',
      limit_exceeded: 'This file goes past one of the limits Solus sets on a recording.',
      timed_out: 'Reading this file took too long.',
      converter_failed: 'Solus could not convert this file.',
      project_cap: 'This project holds 20 GiB of recordings, its limit.',
      interrupted: 'Solus restarted while it read this file. Open it again.',
      filing_failed: 'The recording could not be saved. Try again.'
    })
    expect(copy.unreadableAnswer).toBe('Solus answered in a way this app could not read.')
  })
})

describe('BENCH_COPY.recording: the run view, Raw channels, the camera and the scrubber', () => {
  const copy = BENCH_COPY.recording

  it('reads the header chip and the fixed lines of This recording', () => {
    expect(copy.headerFile('arm.db3')).toBe('File · arm.db3')
    const w = copy.window
    expect(w.title).toBe('This recording')
    expect(w.outside).toBe('Recorded outside Solus (ROS 2 bag)')
    expect(w.outsideMcap).toBe('Recorded outside Solus (MCAP)')
    expect(w.noPart).toBe('A recording never creates a part')
    expect(w.baselineless).toBe('Judged without a baseline')
    expect(w.rebased).toBe('Recorded on simulated time: placed at when it was opened')
    expect(w.capped).toBe('Only the first 512 MiB of this recording was kept at full rate')
    expect(w.longCut).toBe('Only the first 6 hours of this recording were kept')
    expect(w.judgedFailed).toBe('Its checks could not be run')
  })

  it('reads the counted lines of This recording, one and many', () => {
    const w = copy.window
    expect(w.length('arm.db3', '6 min')).toBe('arm.db3 · 6 min')
    expect(w.mapped(1, 0)).toBe('1 topic · 0 mapped to parts')
    expect(w.mapped(7, 3)).toBe('7 topics · 3 mapped to parts')
    expect(w.unchecked(1)).toBe('1 check needs a limit on a part')
    expect(w.unchecked(4)).toBe('4 checks need a limit on a part')
    expect(w.hint('Rover', 5)).toBe("Its topics match Rover's (5)")
    expect(w.cut(1)).toBe('1 more channel not kept')
    expect(w.cut(9)).toBe('9 more channels not kept')
    expect(w.refusedNames(1)).toBe('1 name Solus does not read')
    expect(w.refusedNames(2)).toBe('2 names Solus does not read')
  })

  it('reads Raw channels, the camera label and the scrubber', () => {
    const raw = copy.raw
    expect(raw.title(3)).toBe('Raw channels · 3')
    expect([raw.noPart, raw.viewRaw, raw.noSeries, raw.map]).toEqual([
      'No part',
      'View raw',
      'No series to show',
      'Map'
    ])
    expect(raw.typeRate('sensor_msgs/msg/Imu', 100)).toBe('sensor_msgs/msg/Imu · 100 Hz')
    expect(raw.typeRate('sensor_msgs/msg/Imu', null)).toBe('sensor_msgs/msg/Imu')
    expect(copy.camera.recordedFrom('/camera/image_raw')).toBe(
      'recorded video · from /camera/image_raw'
    )
    expect(copy.scrubber.label).toBe('Replay · 1x speed')
    expect(copy.scrubber.marks).toBe('red marks: findings in this recording')
    expect(copy.scrubber.at('02:14', '06:12')).toBe('02:14 / 06:12')
  })
})

// SOLUSDEV-330 P7-17: SOL's looks (spec 1.17; live-bench.md Appendix B), word for word.
describe('BENCH_COPY.look', () => {
  const look = BENCH_COPY.look

  it('reads the camera chip and its tooltip', () => {
    expect(look.watching).toBe('SOL is watching')
    expect(look.watchingFor('0:42')).toBe('Watching · 0:42')
    expect(look.tooltip(3, 40, 5)).toBe('SOL looked 3 of 40 times · 5 model calls')
    expect(look.tooltip(1, 40, 1)).toBe('SOL looked 1 of 40 times · 1 model call')
    expect(look.tooltip(0, 40, 0)).toBe('SOL looked 0 of 40 times · 0 model calls')
  })

  it('reads the six notes', () => {
    expect(look.notes).toEqual({
      cap_reached: "SOL has used this session's looks",
      budget: 'SOL cannot look: your credits or trial limit stop it',
      rate_limited: 'SOL is waiting: too many model calls this minute',
      breaker: 'SOL stopped looking for a minute after failed looks',
      turn: 'SOL waits while it answers you',
      no_picture: 'SOL had no picture from this camera'
    })
  })

  it("reads the look finding's strip", () => {
    expect(look.finding).toEqual({
      label: "SOL's look",
      sees: 'What SOL saw',
      what: 'What to check',
      hidden: 'Only the person who added this camera can see what SOL saw.'
    })
  })

  it('reads the stopped line', () => {
    expect(look.stopped(12, 15)).toBe('SOL looked 12 times · 15 model calls')
    expect(look.stopped(1, 1)).toBe('SOL looked 1 time · 1 model call')
    expect(look.stopped(0, 1)).toBe('1 model call')
    expect(look.stopped(0, 4)).toBe('4 model calls')
  })
})
