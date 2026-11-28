/**
 * Every fixed string and formatter of the Digital twin (SOLUSDEV-330 P8, spec 1.15), exact.
 * Twin components import `TWIN_COPY`; none types its own words. One wording means both SOL modes.
 */
import type { BindingReason, TwinReason } from './twin.types'

/** `a`, `a and b`, `a, b and c`. */
const joinNames = (names: readonly string[]): string =>
  names.length < 2 ? (names[0] ?? '') : `${names.slice(0, -1).join(', ')} and ${names.at(-1)}`

export const TWIN_COPY = {
  title: (names: readonly string[]): string => `Digital twin · ${joinNames(names)}`,
  meta: (ago: string): string => `workspace · synced ${ago}`,
  metaUnknown: 'workspace',
  footer: 'From your workspace · no CAD API calls from here',
  footerReplay: 'Driven by the recording',
  noPin: "Geometry is today's; this run has no pinned geometry.",
  sceneLive: "A simulation model's 3D view is live only; a recording replays its parts' windows.",
  legend: { live: 'live', design: 'design only', finding: 'finding', expected: 'expected pose' },
  designOnly: (name: string): string => `${name}: design only`,
  notOnBench: (name: string): string => `${name}: not on the bench`,
  lastData: (name: string, ago: string): string => `${name}: last data ${ago} ago`,
  hiddenBody: 'design only',
  notConnected: 'Not connected',
  wholeRobot: 'Whole robot',
  reason: {
    no_stored_geometry: 'No stored geometry for this revision. Sync this node in the Workspace.',
    too_large: 'Too large to draw here (over 8 MiB).',
    too_detailed: 'Too detailed to draw here.',
    unreadable: 'Its stored geometry could not be read.',
    preparing: 'Preparing geometry',
    connection_revoked: 'The CAD connection was revoked.',
    no_geometry_here: 'Geometry cannot be made on this server.',
    over_twin_cap:
      'Past the 128 bodies or 50,000 triangles a twin draws, or the 128 parts one CAD element gives.',
    not_in_workspace: 'This body is no longer in your workspace.',
    no_size: 'This body has no size in the synced copy.'
  } as const satisfies Record<TwinReason, string>,
  binding: {
    fromMateOrder: "direction from the CAD's mate order",
    zeroNotConfirmed: 'zero not confirmed',
    zeroOutOfRange: 'zero out of range',
    noLimits: 'no limits',
    no_joint_frame: 'joint frame not in the synced CAD',
    two_joints: 'two joints move this body',
    no_position_channel: 'no position signal',
    two_position_channels: 'two position signals',
    shared_joint: 'two parts drive this joint',
    two_cad_links: 'linked to two CAD nodes',
    notAPosition: (unit: string): string => `position in ${unit}: not an angle or a length`
  } as const satisfies Record<Exclude<BindingReason, 'zero_out_of_range'>, string> &
    Record<string, string | ((unit: string) => string)>,
  linkBroken: (name: string): string => `Link broken after sync: ${name} is no longer in the CAD`,
  connect: 'Connect',
  sourceChanged: 'Source changed · sync in Workspace',
  zero: {
    title: 'Joint zero',
    line: 'The angle or length the joint reads when the part reports 0.',
    unitDeg: '°',
    unitMm: 'mm',
    save: 'Save zero',
    clear: 'Clear',
    repoOwned: "This part's calibration is kept in its repo.",
    reversed: 'Turns the other way (mounted reversed)',
    /** The part's config changed under the form (409 or 412): it is read again, the entry kept. */
    conflict: "The part's settings changed meanwhile. Save again.",
    refused: 'The zero could not be saved.'
  },
  teamBusy: 'Geometry is being prepared for your team; it will come.',
  /** The viewer could not draw on this computer (no WebGL): the window keeps its words. */
  unavailable: '3D is not available on this computer.',
  menuRow: (kind: 'assembly' | 'part'): string => (kind === 'assembly' ? 'assembly' : 'part'),
  onBench: 'On the bench'
} as const
