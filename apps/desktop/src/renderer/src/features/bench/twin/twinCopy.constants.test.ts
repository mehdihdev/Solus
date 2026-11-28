// SOLUSDEV-330 P8-12: the twin's fixed words (spec 1.15), exact.
import { describe, expect, it } from 'vitest'
import type { TwinReason } from './twin.types'
import { TWIN_COPY } from './twinCopy.constants'

const REASONS: readonly TwinReason[] = [
  'no_stored_geometry',
  'too_large',
  'too_detailed',
  'unreadable',
  'preparing',
  'connection_revoked',
  'no_geometry_here',
  'over_twin_cap',
  'not_in_workspace',
  'no_size'
]

describe('TWIN_COPY', () => {
  it('titles the window with the names joined', () => {
    expect(TWIN_COPY.title(['Arm assembly'])).toBe('Digital twin · Arm assembly')
    expect(TWIN_COPY.title(['a', 'b'])).toBe('Digital twin · a and b')
    expect(TWIN_COPY.title(['a', 'b', 'c'])).toBe('Digital twin · a, b and c')
    expect(TWIN_COPY.title(['a', 'b', 'c', 'd'])).toBe('Digital twin · a, b, c and d')
  })

  it('reads the meta line, the footers and the pin line', () => {
    expect(TWIN_COPY.meta('3 days ago')).toBe('workspace · synced 3 days ago')
    expect(TWIN_COPY.metaUnknown).toBe('workspace')
    expect(TWIN_COPY.footer).toBe('From your workspace · no CAD API calls from here')
    expect(TWIN_COPY.footerReplay).toBe('Driven by the recording')
    expect(TWIN_COPY.noPin).toBe("Geometry is today's; this run has no pinned geometry.")
    expect(TWIN_COPY.sceneLive).toBe(
      "A simulation model's 3D view is live only; a recording replays its parts' windows."
    )
  })

  it('reads the legend and the body lines', () => {
    expect(TWIN_COPY.legend).toEqual({
      live: 'live',
      design: 'design only',
      finding: 'finding',
      expected: 'expected pose'
    })
    expect(TWIN_COPY.designOnly('gripper')).toBe('gripper: design only')
    expect(TWIN_COPY.notOnBench('gripper')).toBe('gripper: not on the bench')
    expect(TWIN_COPY.lastData('wrist', '11 s')).toBe('wrist: last data 11 s ago')
    expect(TWIN_COPY.hiddenBody).toBe('design only')
    expect(TWIN_COPY.notConnected).toBe('Not connected')
    expect(TWIN_COPY.wholeRobot).toBe('Whole robot')
  })
})

describe("TWIN_COPY's reasons and controls", () => {
  it('has a reason line for every TwinReason, exact', () => {
    expect(Object.keys(TWIN_COPY.reason).sort()).toEqual([...REASONS].sort())
    expect(TWIN_COPY.reason).toEqual({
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
    })
  })

  it('reads the binding words', () => {
    const { notAPosition, ...words } = TWIN_COPY.binding
    expect(words).toEqual({
      fromMateOrder: "direction from the CAD's mate order",
      zeroNotConfirmed: 'zero not confirmed',
      zeroOutOfRange: 'zero out of range',
      noLimits: 'no limits',
      no_joint_frame: 'joint frame not in the synced CAD',
      two_joints: 'two joints move this body',
      no_position_channel: 'no position signal',
      two_position_channels: 'two position signals',
      shared_joint: 'two parts drive this joint',
      two_cad_links: 'linked to two CAD nodes'
    })
    expect(notAPosition('%')).toBe('position in %: not an angle or a length')
  })

  it('reads the link, connect, change, zero, busy and menu words', () => {
    expect(TWIN_COPY.linkBroken('gripper')).toBe(
      'Link broken after sync: gripper is no longer in the CAD'
    )
    expect(TWIN_COPY.connect).toBe('Connect')
    expect(TWIN_COPY.sourceChanged).toBe('Source changed · sync in Workspace')
    expect(TWIN_COPY.zero).toEqual({
      title: 'Joint zero',
      line: 'The angle or length the joint reads when the part reports 0.',
      unitDeg: '°',
      unitMm: 'mm',
      save: 'Save zero',
      clear: 'Clear',
      repoOwned: "This part's calibration is kept in its repo.",
      reversed: 'Turns the other way (mounted reversed)',
      conflict: "The part's settings changed meanwhile. Save again.",
      refused: 'The zero could not be saved.'
    })
    expect(TWIN_COPY.teamBusy).toBe('Geometry is being prepared for your team; it will come.')
    expect(TWIN_COPY.unavailable).toBe('3D is not available on this computer.')
    expect(TWIN_COPY.menuRow('assembly')).toBe('assembly')
    expect(TWIN_COPY.menuRow('part')).toBe('part')
    expect(TWIN_COPY.onBench).toBe('On the bench')
  })
})
