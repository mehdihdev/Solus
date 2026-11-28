/**
 * Every fixed string and formatter of a robot computer on the bench (SOLUSDEV-330 P10, spec 1.19),
 * exact; the wireflow's Appendix B states the same words. Robot link components import
 * `ROBOT_LINK_COPY` and `LINK_ERRORS`; none types its own words. Names from a robot computer
 * (`computer`) are data: callers render the result as React text only.
 */
import type { EncoderWord, LinkFallbackReason } from '../benchScreen.types'
import type { RobotPullStopReason } from './robotLinkWire'

type Figure = number | string

/** A count of exactly one takes the singular form. */
const one = (n: Figure): boolean => String(n) === '1'

/** `· {n} {word}` when `n` is not 0, else nothing. */
const counted =
  (word: string) =>
  (n: number): string =>
    n === 0 ? '' : `· ${n} ${word}`

const ENCODER_WORDS = {
  hardware: 'hardware H.264',
  x264: 'x264 (software)',
  vp8: 'VP8 (software)'
} as const satisfies Record<EncoderWord, string>

/**
 * The server's fixed link sentences (spec 1.19 `LINK_ERRORS`), a closed set: a row's `error` that
 * is not one of them is not shown. The last is onboarding's own `agent_missing` sentence.
 */
export const LINK_ERRORS = [
  'The robot computer sent more than agreed.',
  "The robot computer's streamer stopped.",
  'The link to the robot computer was lost.',
  'Live Bench streaming is not set up on this computer.',
  "The decoder for this computer's topics could not be confined.",
  'Solus only listens to this device: its driver tried to send.',
  'Another program is talking on this bus on the robot computer: stop it there first.',
  'The Solus helper is not installed on the robot computer yet.'
] as const

export const ROBOT_LINK_COPY = {
  topology: {
    /** `{computer}: {carrier} {rate} Hz · {lost}% lost`; an unknown rate is left out, an
     *  unknown loss reads the bench's `drops not counted`. */
    line: (computer: string, carrier: string, rate: Figure | null, lost: Figure | null): string =>
      `${computer}: ${rate === null ? carrier : `${carrier} ${rate} Hz`} · ${
        lost === null ? 'drops not counted' : `${lost}% lost`
      }`,
    carrier: { udp: 'UDP', ssh: 'SSH' },
    fallback: {
      udp_silent: '· UDP did not arrive',
      udp_stopped: '· UDP stopped arriving',
      ssh_only: '· SSH only',
      no_cipher: '· SSH only: no cipher on this computer'
    } as const satisfies Record<LinkFallbackReason, string>,
    late: counted('late'),
    refused: counted('refused'),
    encoder: ENCODER_WORDS,
    video: (encoders: readonly EncoderWord[]): string =>
      `video: ${encoders.map((word) => ENCODER_WORDS[word]).join(', ')}`,
    cpu: (n: Figure): string => `· ${n}% CPU on the robot`
  },
  camera: {
    footer: (
      fps: Figure,
      width: Figure,
      height: Figure,
      encoder: string,
      computer: string
    ): string => `${fps} fps · ${width} x ${height} · ${encoder} on ${computer}`,
    noEncoder: (computer: string): string => `No video encoder on ${computer}; numbers only`
  },
  pull: {
    progress: (done: Figure, total: Figure): string =>
      `Pulling the robot's recording · ${done} of ${total} MB`,
    cancel: 'Cancel',
    filled: (n: Figure, seconds: Figure): string =>
      one(n) ? `Filled 1 gap (${seconds} s)` : `Filled ${n} gaps (${seconds} s)`,
    afterWriteUp: "Pulled after the write-up: regenerate it to include the robot's recording",
    deleted: 'Deleted from the robot computer.',
    stopped: {
      run_cap: 'The robot stopped recording: this run reached its size cap.',
      total_cap: 'The robot stopped recording: its recordings reached their total cap.',
      disk: 'The robot stopped recording: its disk is nearly full.',
      session_cap: "Stopped: this run's recording budget is used up; the rest stays on the robot.",
      project_cap: "Stopped: this project's recordings reached their cap.",
      digest: "Stopped: the pulled recording did not match the robot's copy.",
      unreachable: 'Stopped: Solus could not reach the robot computer.',
      converter_failed: "Stopped: the robot's recording could not be converted.",
      cancelled: 'The pull was cancelled; the recording stays on the robot.'
    } as const satisfies Record<RobotPullStopReason, string>
  },
  leftovers: {
    line: (date: string, computer: string, mb: Figure): string =>
      `A recording from ${date} is still on ${computer} (${mb} MB)`,
    pull: 'Pull',
    delete: 'Delete',
    keep: 'Keep',
    confirm: (date: string, computer: string, mb: Figure): string =>
      `Delete the recording from ${date} on ${computer} (${mb} MB)? It cannot be undone.`,
    others: (n: Figure, mb: Figure, computer: string): string =>
      one(n)
        ? `1 other recording uses ${mb} MB on ${computer}.`
        : `${n} other recordings use ${mb} MB on ${computer}.`
  }
} as const
