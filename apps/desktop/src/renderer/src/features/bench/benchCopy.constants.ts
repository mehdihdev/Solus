/**
 * Every fixed string and formatter of the bench screen (live-bench.md §3 to §15,
 * Appendix B "Fixed copy"). Components import `BENCH_COPY`; no bench component
 * types its own words. One wording means both SOL modes.
 */
import type { BenchWindowKind, MeasureLimitKey } from './benchScreen.types'
import type { ImportReason, RecordingFileRefusal } from './recordings/recordingApi'

const SEP = ' · '
const SECONDS_PER_MINUTE = 60
const SECONDS_PER_HOUR = 3600
const MS_PER_SECOND = 1000
const WHOLE_HZ_FROM = 10
const LOST_SHOWN_FROM = 0.1

const wholeSeconds = (seconds: number): number =>
  Number.isFinite(seconds) && seconds > 0 ? Math.floor(seconds) : 0

const pad2 = (n: number): string => String(n).padStart(2, '0')

/** `4 s`, `3 min`, `2 h`. */
const duration = (ms: number): string => {
  const s = wholeSeconds(ms / MS_PER_SECOND)
  if (s < SECONDS_PER_MINUTE) return `${s} s`
  if (s < SECONDS_PER_HOUR) return `${Math.floor(s / SECONDS_PER_MINUTE)} min`
  return `${Math.floor(s / SECONDS_PER_HOUR)} h`
}

/** `00:42`, `1:02:07` past an hour. */
const clock = (seconds: number): string => {
  const s = wholeSeconds(seconds)
  const h = Math.floor(s / SECONDS_PER_HOUR)
  const mmss = `${pad2(Math.floor((s % SECONDS_PER_HOUR) / SECONDS_PER_MINUTE))}:${pad2(s % SECONDS_PER_MINUTE)}`
  return h > 0 ? `${h}:${mmss}` : mmss
}

/** `50 Hz`, `2.5 Hz`. */
const hz = (rate: number): string =>
  `${rate >= WHOLE_HZ_FROM ? Math.round(rate) : Math.round(rate * 10) / 10} Hz`

const plural = (n: number, one: string, many: string): string => `${n} ${n === 1 ? one : many}`

const SECONDS_PER_DAY = 86_400
const JITTER_WHOLE_FROM = 10

/** A delay of `ms >= 1`: `2 ms` under 1 s, `3.2 s` from 1 s. */
const delaySpan = (ms: number): string =>
  ms < MS_PER_SECOND ? `${Math.round(ms)} ms` : `${(ms / MS_PER_SECOND).toFixed(1)} s`

/** A device clock `ms` (at least 1) ahead of the host: `clock ahead 298 ms`. */
const clockAhead = (ms: number): string => `clock ahead ${delaySpan(ms)}`

/**
 * `<1 ms delay` between -1 and 1 ms, `2 ms delay` under 1 s, `3.2 s delay` from 1 s; at or below
 * -1 ms the device's clock runs ahead of the host (the server's delay is signed): `clock ahead 298 ms`.
 * On a link whose clock state is `host` the host stamps both times, so no device clock can run
 * ahead: any delay below 1 ms, negative ones included, reads `<1 ms delay`.
 */
const delayWords = (ms: number, hostClock = false): string => {
  if (ms <= -1 && !hostClock) return clockAhead(-ms)
  if (ms < 1) return '<1 ms delay'
  return `${delaySpan(ms)} delay`
}

/** `14:02:11`: the local wall time of an epoch instant. */
const localClock = (ms: number): string => {
  const at = new Date(ms)
  return [at.getHours(), at.getMinutes(), at.getSeconds()].map(pad2).join(':')
}

/** A span of `ms >= 0`: `400 ms`, `12.3 s`, `2 min 5 s`, `2 h 5 min`, `25 d 3 h`. */
const offsetSpan = (ms: number): string => {
  if (ms < MS_PER_SECOND) return `${Math.round(ms)} ms`
  const s = ms / MS_PER_SECOND
  if (s < SECONDS_PER_MINUTE) return `${s.toFixed(1)} s`
  const whole = Math.floor(s)
  if (whole < SECONDS_PER_HOUR)
    return `${Math.floor(whole / SECONDS_PER_MINUTE)} min ${whole % SECONDS_PER_MINUTE} s`
  if (whole < SECONDS_PER_DAY)
    return `${Math.floor(whole / SECONDS_PER_HOUR)} h ${Math.floor((whole % SECONDS_PER_HOUR) / SECONDS_PER_MINUTE)} min`
  return `${Math.floor(whole / SECONDS_PER_DAY)} d ${Math.floor((whole % SECONDS_PER_DAY) / SECONDS_PER_HOUR)} h`
}

/** `imu`; `elbow and imu`; `elbow, imu and 2 more`. */
const listNames = (names: readonly string[], more = 0): string => {
  if (more > 0) return `${names.join(', ')} and ${more} more`
  if (names.length < 2) return names[0] ?? ''
  return `${names.slice(0, -1).join(', ')} and ${names[names.length - 1]}`
}

const dropsWord = (drops: number | null): string =>
  drops === null ? 'drops not counted' : `${drops} dropped`

const joinParts = (parts: readonly (string | null)[]): string =>
  parts.filter((p): p is string => p !== null && p !== '').join(SEP)

/** A source's own noun, used in place when a limits line has several sources. */
const SOURCE_NOUN = {
  config: 'your config',
  definition: 'datasheet',
  scene: 'scene model',
  sim: 'simulation',
  measured: 'recorded baseline',
  learned: 'earlier sessions',
  derived: 'derived from the limit'
} as const

type BoundSource = keyof typeof SOURCE_NOUN

const sourceNoun = (source: string): string =>
  source in SOURCE_NOUN ? SOURCE_NOUN[source as BoundSource] : source

interface LimitPhrase {
  phrase: string
  source: string
}

/** `Limits -90° to 90°, rated current 1.2 A. Source: datasheet.`, or each source in place. */
const limitsLine = (parts: readonly LimitPhrase[]): string => {
  if (parts.length === 0) return ''
  const sources = new Set(parts.map((p) => p.source))
  if (sources.size === 1) {
    return `${parts.map((p) => p.phrase).join(', ')}. Source: ${sourceNoun(parts[0].source)}.`
  }
  return `${parts.map((p) => `${p.phrase} (${sourceNoun(p.source)})`).join(', ')}.`
}

export const BENCH_COPY = {
  empty: {
    title: 'Add to the bench',
    sub: 'Hardware you have onboarded, a CAD node, a Simulation scene or a recording'
  },
  /** The screen with no project open. */
  noProject: {
    title: 'Live Bench watches connected hardware',
    body: 'Open a project to see connected hardware telemetry.',
    status: 'NO PROJECT OPEN'
  },
  add: '+ Add',
  status: {
    live: (n: number) => `Live${SEP}${plural(n, 'part', 'parts')}`,
    waiting: 'Connected · no data yet',
    off: 'Not connected',
    ended: 'Session ended',
    run: (name: string) => `Session${SEP}${name}`
  },
  findings: {
    chip: (n: number) => plural(n, 'finding', 'findings'),
    listTitle: 'Findings',
    /** The accessible name of a tag button. */
    tag: (tag: string) => `Finding ${tag}`,
    /** The chip after the first three tags of a part or a robot, and its accessible name. */
    more: (n: number) => `+${n}`,
    moreLabel: (n: number) => plural(n, 'more finding', 'more findings'),
    /** In the chip's place when the findings read failed (never drawn as "no findings"). */
    unavailable: 'Findings unavailable',
    /** A finding SOL cited that the bench's own list does not hold, while it is read by id. */
    opening: 'Opening the finding.',
    /** That finding could not be read (gone, or not visible to this person). */
    notFound: 'This finding is unavailable.'
  },
  record: {
    idle: 'Record',
    timer: (seconds: number) => `REC ${clock(seconds)}`,
    why: 'Record needs a part on the bench streaming from this computer.',
    /** Every session holding the recording is dead: nothing counts until Stop files it. */
    stop: 'Stop',
    stalled: 'Recording stopped with its session. Stop files it.',
    /** A recording of the person's own ended without their stop, by its run's status. */
    ended: {
      truncated: 'The recording reached its size limit and was saved.',
      completed: 'The recording ended and was saved.',
      interrupted: 'The recording stopped when its connections ended. What it captured was saved.',
      unknown: 'The recording ended.'
    }
  },
  header: {
    saveFailed: 'This bench could not be saved on this computer.',
    full: 'The bench is full. Take something off first.',
    loadFailed: 'The bench could not load its parts.',
    retry: 'Retry',
    blocked: 'Live data is blocked for this account. Ask your team owner.',
    reconnecting: 'Reconnecting. Values update every few seconds until then.',
    busy: (board: string) => `Something else is using ${board}.`,
    /** A start refused with `too_many_sessions`: no count, and the next step. */
    tooManySessions: 'This project already has as many sessions running as it can. Stop one first.',
    /** The session list kept on screen after its newest read failed (decision 35). */
    stale: (ms: number) => `Reconnecting${SEP}last update ${duration(ms)} ago`,
    /** What a screen reader is told of that line: fixed, so the count is not read every second. */
    staleSpoken: 'Reconnecting. The bench shows its last update.'
  },
  picker: {
    /** `imu`; `elbow and imu`; `elbow, imu and 2 more`. */
    label: (names: readonly string[], more = 0) => listNames(names, more),
    wholeRobot: (name: string) => `${name} (whole robot)`,
    takeOff: 'Take off the bench',
    gone: 'No longer available',
    mixed: (connected: number, total: number) => `${connected} of ${total} connected`
  },
  window: {
    kinds: {
      actuator: 'actuator',
      imu: 'imu',
      scalar: 'sensor',
      actuators: 'actuators',
      camera: 'camera',
      cameras: 'cameras',
      lidar: 'lidar',
      scene: 'scene model',
      topology: 'links',
      datacheck: 'checks',
      raw: 'raw',
      run: 'run',
      add: 'add',
      // The twin's kind slot is its meta (live-bench.md §6): `TWIN_COPY.metaUnknown` until synced.
      twin: 'workspace'
    } as const satisfies Record<BenchWindowKind, string>,
    titles: {
      topology: 'Topology',
      datacheck: 'Data check',
      raw: (n: number) => `Raw channels${SEP}${n}`,
      scene: 'Scene',
      actuators: (n: number) => `Actuators${SEP}${n}`
    },
    /** A part window's title, `name · model`. */
    part: (name: string, model: string | null) => joinParts([name, model]),
    /** An Actuators tab, `Arm · 3`. */
    group: (name: string, n: number) => `${name}${SEP}${n}`,
    other: (n: number) => `Other${SEP}${n}`,
    signalFor: (part: string) => `Signal for ${part}`,
    identifying: 'Identifying',
    noData: 'no data yet',
    lastData: (ms: number) => `last data ${duration(ms)} ago`,
    noSignals: 'This part lists no signals in its config yet.',
    /** `50 Hz · 0 dropped · via <device> · clock ok`; the IMU footer passes no `via`. */
    footer: (
      rate: number | null,
      drops: number | null,
      via: string | null = null,
      clock: string | null = null
    ) =>
      joinParts([
        rate === null ? null : hz(rate),
        dropsWord(drops),
        via ? `via ${via}` : null,
        clock
      ]),
    /** The clock word ending a part window's footer. */
    clockWord: {
      ok: 'clock ok',
      estimating: 'estimating',
      asSent: 'as sent',
      unknown: 'clock unknown'
    }
  },
  state: {
    inRange: (q: string) => `${q}${SEP}in range`,
    notChecked: (q: string) => `${q}${SEP}not checked yet`,
    noLimit: (q: string) => `${q}${SEP}no limit set`,
    noDataYet: (q: string) => `${q}${SEP}no data yet`,
    lastData: (q: string, ms: number) => `${q}${SEP}last data ${duration(ms)} ago`
  },
  bounds: {
    band: {
      config: 'expected band from your config',
      definition: 'expected band from the datasheet',
      scene: 'expected band from the scene model',
      sim: 'expected band from the simulation',
      measured: 'expected band from a recorded baseline',
      learned: 'expected band from earlier sessions',
      derived: 'expected band derived from the limit'
    } as const satisfies Record<BoundSource, string>,
    limitsSource: {
      config: 'Source: your config.',
      definition: 'Source: datasheet.',
      scene: 'Source: scene model.',
      sim: 'Source: simulation.',
      measured: 'Source: recorded baseline.',
      learned: 'Source: earlier sessions.',
      derived: 'Source: derived from the limit.'
    } as const satisfies Record<BoundSource, string>,
    /** Values come formatted with their unit (`-90°`, `1.2 A`); a rated value is `hi`. */
    phrase: {
      position: (lo: string, hi: string) => `Limits ${lo} to ${hi}`,
      current: (_lo: string, hi: string) => `rated current ${hi}`,
      temperature: (_lo: string, hi: string) => `rated temperature ${hi}`,
      voltage: (lo: string, hi: string) => `rated voltage ${lo} to ${hi}`,
      other: (lo: string, hi: string, quantity: string) => `${quantity} limit ${lo} to ${hi}`
    },
    /** The whole limits line from its phrases and their sources. */
    limits: (parts: readonly LimitPhrase[]) => limitsLine(parts)
  },
  imu: {
    groups: {
      orientation: 'Orientation',
      /** A quaternion beside an Euler orientation; alone it is the `Orientation` group. */
      quaternion: 'Quaternion',
      accel: 'Acceleration',
      gyro: 'Rotation rate'
    },
    rates: (x: number, y: number, z: number, unit: string) =>
      `rates ${[x, y, z].map((v) => v.toFixed(1)).join(SEP)} ${unit}`
  },
  /** A camera part's window, the Cameras window and the Set limits form (SOLUSDEV-330 P5). */
  camera: {
    pickTitle: 'Pick the camera on this computer',
    pickButton: 'Use this camera',
    noCamera: 'No camera is connected to this computer.',
    picked: (label: string) =>
      `Picked by you: ${label}. Two cameras of the same model can swap after you replug them.`,
    change: 'Change camera',
    opening: 'Opening the camera',
    failed: 'Solus could not open the camera. Another app may be using it.',
    /** A capture that had been delivering frames ended (ruling D4.3). */
    ended:
      'The camera stopped. Check that it is still connected, then take it off the bench and add it again.',
    encoderFailed: 'Video is not being recorded: the encoder stopped. The measures go on.',
    reconnecting: 'Reconnecting this camera to Solus.',
    linkFailed: 'This camera is not reaching Solus. Take it off the bench and add it again.',
    /** The rail's Live Bench item while cameras run off the page (decision 32). */
    onAway: (count: number) =>
      count === 1
        ? '1 camera on: its session is recording'
        : `${count} cameras on: their sessions are recording`,
    /** `15 fps · 640 x 360 · 0.2 s behind`; an unknown part is left out. */
    footer: (
      fps: number | null,
      width: number | null,
      height: number | null,
      behindMs: number | null
    ) =>
      joinParts([
        fps === null ? null : `${Math.round(fps)} fps`,
        width === null || height === null ? null : `${width} x ${height}`,
        behindMs === null ? null : `${Math.round(behindMs / 100) / 10} s behind`
      ]),
    recordedVideo: 'recorded video',
    videoUnavailable: 'The recorded video could not be read.',
    group: (n: number) => `Cameras${SEP}${n}`,
    setLimits: 'Set limits',
    save: 'Save',
    cancel: 'Cancel',
    limitLabels: {
      frame_rate_min_hz: 'Lowest frame rate (Hz)',
      brightness_min_pct: 'Darkest picture (%)',
      brightness_max_pct: 'Brightest picture (%)',
      closest_range_min_m: 'Closest object (m)'
    } as const satisfies Record<MeasureLimitKey, string>,
    saved: 'Saved. The checks use it now.',
    conflict: "The part's settings changed meanwhile. Open them again.",
    refused: 'The limit could not be saved.',
    /** P5C (§6, "The part's own camera"): which camera is the part's own. No serial number. */
    looking: "Looking for this part's camera",
    tiedBySerial: (port: string) =>
      `This part's camera, found by its serial number, in USB port ${port}.`,
    tiedByPort: (port: string) =>
      `This part is the camera in USB port ${port}. It has no serial number of its own, so keep it in that port.`,
    atPort: (label: string, port: string) =>
      `This part is the camera in USB port ${port}. ${label} is in that port now. Use it if it is the same camera.`,
    absent: "This part's camera is not plugged into this computer.",
    absentAtPort: (port: string) =>
      `This part is the camera in USB port ${port}, and no camera is plugged in there. Plug it back into that port.`,
    lookAgain: 'Look again',
    twins: (port: string) =>
      `More than one camera here has this camera's name, and Solus cannot tell which one is in USB port ${port}. Pick the one in that port.`,
    pickedTwin: (label: string, port: string) =>
      `Picked by you: ${label}. This part is the camera in USB port ${port}; Solus cannot check which of the identical cameras you picked.`,
    shared:
      "More than one camera here has this part's serial number, so Solus cannot tell which one it is. Pick it; onboarding them again ties each to its USB port.",
    cannotTell: "Solus cannot tell which camera on this computer is this part's. Pick it yourself.",
    noPorts: 'This computer does not say which USB port a camera is in. Pick the camera yourself.',
    numbered: (label: string, n: number) => `${label}${SEP}${n}`
  },
  lidar: {
    /** `closest object 0.4 m`: metres, two decimals at most. */
    closest: (m: number) => `closest object ${Math.round(m * 100) / 100} m`,
    /** `10 Hz · 360 points`; the rate is left out until two scans have arrived. */
    footer: (rate: number | null, points: number) =>
      joinParts([rate === null ? null : hz(rate), `${points} points`]),
    noScan: 'No scan yet. Scans arrive from recordings and robot topics.',
    /** Under a recording, while no recorded scan is at the playhead (P11-B item 3). */
    noScanAtPlayhead: 'No scan at the playhead yet.',
    noPoints: 'This computer cannot draw the point cloud.'
  },
  topology: {
    mine: 'This computer',
    teammate: "A teammate's computer",
    sim: 'Simulator',
    chain: (parts: readonly string[]) => parts.join(' › '),
    /**
     * `serial · 50 Hz · 0 dropped · 2 ms delay`; `0.2% lost` instead of the count from 0.1%.
     * `hostClock`: the link's clock state is `host` (no `clock ahead` word).
     */
    health: (
      carrier: string | null,
      rate: number | null,
      drops: number | null,
      lostPct: number | null = null,
      delayMs: number | null = null,
      hostClock = false
    ) =>
      joinParts([
        carrier === 'local' ? 'this computer' : carrier,
        rate === null ? null : hz(rate),
        lostPct !== null && lostPct >= LOST_SHOWN_FROM ? `${lostPct}% lost` : dropsWord(drops),
        delayMs === null ? null : delayWords(delayMs, hostClock)
      ]),
    lost: (pct: number) => `${pct}% lost`,
    dropsUnknown: 'drops not counted',
    /**
     * `<1 ms delay`, `2 ms delay`, `3.2 s delay`; `clock ahead 298 ms` at or below -1 ms, except on
     * a link whose clock state is `host` (`hostClock`), where a negative delay reads `<1 ms delay`.
     */
    delay: (ms: number, hostClock = false) => delayWords(ms, hostClock),
    /** `clock ahead 298 ms`: a device clock `ms` (at least 1) ahead of the host. */
    ahead: (ms: number) => clockAhead(ms),
    /** `Clocks: aligned · 1 since boot · zero at 14:02:11 · ±0.4 ms · 1 wrap · 1 reset`. */
    clocks: (word: string, parts: readonly string[]) => `Clocks: ${[word, ...parts].join(SEP)}`,
    clockWords: {
      aligned: 'aligned',
      estimating: 'estimating',
      asSent: 'as sent',
      unknown: 'unknown'
    },
    moved: {
      sinceBoot: (n: number) => `${n} since boot`,
      recorded: (n: number) => `${n} recorded`
    },
    /** The local time of the instant `ms` after the epoch: when a since-boot clock read zero. */
    zeroAt: (ms: number) => `zero at ${localClock(ms)}`,
    /** `offset +25 d 3 h`, `offset -2 h 5 min`. */
    offset: (ms: number) => `offset ${ms < 0 ? '-' : '+'}${offsetSpan(Math.abs(ms))}`,
    jitter: (ms: number) => `±${ms < JITTER_WHOLE_FROM ? ms.toFixed(1) : Math.round(ms)} ms`,
    wraps: (n: number) => plural(n, 'wrap', 'wraps'),
    resets: (n: number) => plural(n, 'reset', 'resets')
  },
  datacheck: {
    rateSteady: 'Rate steady',
    rateNotChecked: 'Rate not checked',
    noDrops: 'No drops',
    dropped: (n: number) => `${n} dropped`,
    dropsUnknown: 'Drops not counted',
    unitsKnown: 'Units known',
    unitMissing: (n: number) => `Unit missing on ${plural(n, 'signal', 'signals')}`,
    noReference: 'No reference yet',
    noReferenceSentence:
      'There is no expected value to compare against. A datasheet or a first recorded session would give one.',
    nothingYet: 'Nothing has arrived yet, so nothing can be checked.',
    /** No assessment held because the checks read failed (never `nothingYet`). */
    readFailed: 'The checks could not be read.',
    cannotHeading: 'Cannot be checked yet',
    /** The one quiet line when a camera part had rules set aside (decision 33). */
    setAsideCamera: "Actuator checks don't apply to cameras.",
    /** The same, for a lidar part, when no camera had any. */
    setAsideLidar: "Actuator checks don't apply to lidars."
  },
  raw: {
    noPart: 'No part',
    viewRaw: 'View raw',
    rate: (rate: number) => hz(rate)
  },
  noTwin: {
    one: 'No twin: this part is not linked to a CAD node in your workspace. Windows work without one.',
    many: 'No twin: these parts are not linked to a CAD node in your workspace. Windows work without one.'
  },
  menu: {
    title: 'Add to the bench',
    search: 'Search parts, nodes and sessions',
    groups: {
      inGraph: 'Hardware in the workspace graph',
      notInGraph: 'Hardware connections not in the graph',
      workspace: 'From the workspace',
      recordings: 'Recordings'
    },
    addButton: 'Add',
    open: 'Open',
    onBench: 'On the bench',
    /** A CAD row's place among the read's rows of its name, when nothing else tells them apart. */
    cadOf: (n: number, of: number) => `${n} of ${of}`,
    pickParts: (names: readonly string[], more = 0) =>
      `Pick single parts: ${listNames(names, more)}`,
    hideParts: 'Hide single parts',
    sim: {
      title: 'Simulation scenes and tests',
      sub: 'They are added from the Simulation node.',
      open: 'Open'
    },
    onboard: 'Onboard new hardware',
    /** A camera part's row: presence never sees a camera, this computer's video inputs do. */
    cameraHere: 'a camera is on this computer',
    noCameraHere: 'no camera on this computer',
    /** P5C: a camera part's row by its own camera, and the cameras no visible part answers. */
    partCameraHere: 'its camera is plugged in',
    partCameraAtPort: 'a camera is in its USB port',
    partCameraAbsent: 'its camera is not plugged in',
    camerasUntied: (n: number) =>
      n === 1
        ? '1 camera on this computer is not tied to a part you can see.'
        : `${n} cameras on this computer are not tied to a part you can see.`,
    /** A start of more cameras of one root than one camera session takes: never posted. */
    tooManyCameras: (max: number) =>
      `Solus starts at most ${max} cameras of one robot at a time. Pick fewer cameras.`
  },
  restart: {
    title: 'Restart the board to listen?',
    body: (boards: readonly string[]) =>
      boards.length > 1
        ? `Listening to ${listNames(boards)} restarts them. Whatever they are running starts again from the beginning.`
        : `Listening to ${listNames(boards)} restarts it. Whatever it is running starts again from the beginning.`,
    confirm: 'Restart and listen',
    cancel: 'Not now'
  },
  takeOff: {
    body: (name: string) => `${name} is being recorded. Taking it off stops its connection.`,
    last: 'The recording stops too.',
    /** A recorded camera whose session goes on: only its video stops (ruling D4.5). */
    cameraRecorded: (name: string) =>
      `${name} is being recorded. Taking it off the bench stops its video in this recording.`,
    confirm: 'Take it off',
    cancel: 'Keep it'
  },
  sessions: {
    label: (n: number, more = false) => `Sessions${SEP}${n}${more ? '+' : ''}`,
    empty: 'Sessions · 0 · Nothing recorded yet',
    recording: (seconds: number) => `Recording now${SEP}${clock(seconds)}`,
    /** A finished run's chip; a run with no name passes its start time as `when`. */
    chip: {
      today: (name: string, ms: number) => `${name}${SEP}${duration(ms)}${SEP}today`,
      yesterday: (name: string, ms: number) => `Yesterday${SEP}${name}${SEP}${duration(ms)}`,
      older: (day: string, name: string, ms: number) => `${day}${SEP}${name}${SEP}${duration(ms)}`,
      unnamedToday: (time: string, ms: number) => `today ${time}${SEP}${duration(ms)}`
    },
    all: 'All sessions',
    loadMore: 'Load more',
    loadFailed: 'Sessions could not be loaded.',
    importLabel: 'Import a Solus session file (.json)',
    /** Under the import form, once an import has succeeded. */
    imported: (name: string) => `${name} was imported.`,
    backToLive: 'Back to live',
    opened: (when: string) => `opened ${when}`,
    /** A recording opened from a file: its chip's date is its own recorded end (P11-B item 9). */
    recordedOn: (when: string) => `recorded ${when}`
  },
  /** The session view (live-bench.md §11a, P4). Times are formatted by the caller. */
  session: {
    /** `Session · today 14:05 · 3 min 42 s · 14 parts`. */
    line: (when: string, duration: string, parts: string) =>
      `Session${SEP}${when}${SEP}${duration}${SEP}${parts}`,
    replay: 'Replay',
    pause: 'Pause',
    whatHappened: 'What happened',
    writtenBySol: 'written by SOL',
    writing: 'SOL is writing this.',
    writeFailed: 'SOL could not write this.',
    writeAgain: 'Write it again',
    trimmed: 'Some lines are about parts you cannot see, so they are left out.',
    findings: (n: number) => `Findings${SEP}${n}`,
    clickToJump: 'click one to jump',
    noFindings: 'No findings',
    beforeRecording: 'before the recording',
    timeNotRecorded: 'time not recorded',
    onward: (t: string) => `${t} onward`,
    onlyBecause: 'ONLY BECAUSE AN EARLIER SESSION EXISTS',
    showWhatChanged: 'Show what changed',
    whatChanged: 'What changed',
    tryNext: 'What to try next',
    timeline: 'Timeline',
    timelineSub: 'every part, in its own kind of data',
    hint: 'Click a finding to jump to its moment. Open a row to see more of that part.',
    unmapped: 'Not mapped to a part',
    /** `Arm · 6 parts`. */
    group: (name: string, n: number, noun: string) => `${name}${SEP}${n} ${noun}`,
    gap: (n: number) => `${n} samples not recorded at full rate`,
    capStopped: (t: string) => `Full-rate recording stopped at ${t}: the session reached 512 MiB.`,
    /** A camera's recording stopped by its writer (`sensor_stop_reason`, RV4). */
    videoStopped: (t: string) => `Video stopped at ${t}.`,
    /** A range of a camera row the recorded video does not hold (`sensor_gaps`, RV4). */
    videoGap: (n: number) => `${n} video frames not recorded`,
    /** The same range with several camera rows: `sensor_gaps` names no camera (RV4). */
    videoGapShared: (n: number) =>
      n === 1
        ? '1 video frame was not recorded here, on one of the cameras.'
        : `${n} video frames were not recorded here, on one of the cameras.`,
    /** A lost run's recording (`stop_reason` `interrupted`, V6): its API stopped at `t`. */
    interruptedStopped: (t: string) =>
      `Full-rate recording stopped at ${t}: the API recording it stopped, so nothing after that was saved at full rate.`,
    overviewOnly: 'Recorded as an overview only: the project holds 20 GiB of recordings.',
    /** The header, while an overview-only recording runs (V9). */
    recordingOverviewOnly: 'Recording an overview only: the project holds 20 GiB of recordings.',
    /** A refused spool's overview-only session (V6), and the header while it records (V9). */
    spoolUnavailable:
      "Recorded as an overview only: this computer's recording folder was not available.",
    recordingSpoolUnavailable:
      "Full rate is off: this computer's recording folder is not available.",
    /** The header while the run's own reason is unread or unstated (V9). */
    recordingOverviewOnlyUnstated: 'Recording an overview only.',
    downloadRecording: 'Download recording (MCAP)',
    downloadManifest: 'Download session file',
    downloadFailed: 'The file could not be downloaded.',
    drivenByRecording: 'Driven by the recording'
  },
  /** A recording opened from a file: an MCAP file or a ROS 2 bag (SOLUSDEV-330 P6, spec 1.19). */
  recording: {
    menuRow: {
      title: 'MCAP file or ROS bag',
      sub: 'Open a recording from a file. A recording never creates a part.',
      open: 'Open'
    },
    chip: {
      uploading: (name: string, pct: number) => `${name}${SEP}uploading ${pct}%`,
      reading: (name: string) => `${name}${SEP}reading topics`,
      judging: (name: string) => `${name}${SEP}checking`,
      cancel: 'Cancel',
      retry: 'Retry'
    },
    /** A file the desktop refuses before sending it. */
    refused: {
      empty: 'This file is empty.',
      tooLarge: 'This file is larger than 512 MiB, the most Solus opens.',
      notABag: 'Solus opens an MCAP file (.mcap) or a ROS 2 bag file (.db3).'
    } as const satisfies Record<RecordingFileRefusal, string>,
    /** A failed job, by its reason. */
    failed: {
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
    } as const satisfies Record<ImportReason, string>,
    /** An upload's answer the desktop's strict reader refused (never the reader's own words). */
    unreadableAnswer: 'Solus answered in a way this app could not read.',
    headerFile: (name: string) => `File${SEP}${name}`,
    /** The This recording window. */
    window: {
      title: 'This recording',
      length: (name: string, words: string) => `${name}${SEP}${words}`,
      mapped: (n: number, m: number) => `${plural(n, 'topic', 'topics')}${SEP}${m} mapped to parts`,
      outside: 'Recorded outside Solus (ROS 2 bag)',
      outsideMcap: 'Recorded outside Solus (MCAP)',
      noPart: 'A recording never creates a part',
      baselineless: 'Judged without a baseline',
      unchecked: (n: number) => `${plural(n, 'check needs', 'checks need')} a limit on a part`,
      hint: (robot: string, n: number) => `Its topics match ${robot}'s (${n})`,
      rebased: 'Recorded on simulated time: placed at when it was opened',
      cut: (n: number) => `${n} more ${n === 1 ? 'channel' : 'channels'} not kept`,
      refusedNames: (n: number) => `${plural(n, 'name', 'names')} Solus does not read`,
      capped: 'Only the first 512 MiB of this recording was kept at full rate',
      longCut: 'Only the first 6 hours of this recording were kept',
      judgedFailed: 'Its checks could not be run'
    },
    raw: {
      title: (n: number) => `Raw channels${SEP}${n}`,
      noPart: 'No part',
      viewRaw: 'View raw',
      noSeries: 'No series to show',
      map: 'Map',
      typeRate: (type: string, rateHz: number | null) =>
        rateHz === null ? type : `${type}${SEP}${rateHz} Hz`
    },
    camera: {
      recordedFrom: (topic: string) => `recorded video${SEP}from ${topic}`
    },
    scrubber: {
      label: 'Replay · 1x speed',
      marks: 'red marks: findings in this recording',
      at: (now: string, end: string) => `${now} / ${end}`
    }
  },
  // SOLUSDEV-330 P7: SOL's looks (live-bench.md Appendix B): the camera chip, its tooltip and
  // notes, a look finding's strip, the session's stopped line.
  look: {
    watching: 'SOL is watching',
    watchingFor: (left: string) => `Watching · ${left}`,
    tooltip: (used: number, cap: number, calls: number) =>
      `SOL looked ${used} of ${cap} times · ${calls} model ${calls === 1 ? 'call' : 'calls'}`,
    notes: {
      cap_reached: "SOL has used this session's looks",
      budget: 'SOL cannot look: your credits or trial limit stop it',
      rate_limited: 'SOL is waiting: too many model calls this minute',
      breaker: 'SOL stopped looking for a minute after failed looks',
      turn: 'SOL waits while it answers you',
      no_picture: 'SOL had no picture from this camera'
    },
    finding: {
      label: "SOL's look",
      sees: 'What SOL saw',
      what: 'What to check',
      hidden: 'Only the person who added this camera can see what SOL saw.'
    },
    stopped: (looks: number, calls: number) =>
      looks > 0
        ? `SOL looked ${looks} ${looks === 1 ? 'time' : 'times'} · ${calls} model ${calls === 1 ? 'call' : 'calls'}`
        : `${calls} model ${calls === 1 ? 'call' : 'calls'}`
  }
} as const
