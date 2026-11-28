/** The joint zero's read and write (SOLUSDEV-330 P8-21, hardware-config.md "Joint zero"):
 *  `twin_zero` and `twin_direction` in `component.calibration.values`, written through the Set
 *  limits form's client (onboarding's config route), each marked `user`, If-Match on the read
 *  version; a 409 or 412 is a conflict. Clear removes only these two keys. */
import { ApiError } from '../../../lib/api/envelope.types'
import type { EntityHardwareConfig } from '../../../lib/api/hardware'
import type { MeasureLimitClient } from '../windows/MeasureLimitForm'
import type { JointKind } from './twin.types'
import { TWIN_COPY } from './twinCopy.constants'

export type TwinZeroOutcome = 'saved' | 'conflict' | 'refused'
/** What Save writes: the zero in the joint's unit, and the direction. Null: Clear. */
export interface TwinZeroChange {
  zero: number
  direction: 1 | -1
}
export interface TwinZeroRead {
  version: number
  config: EntityHardwareConfig | null
  zero: number | null
  direction: 1 | -1
  /** The calibration's `owner` is `repo`: it is not written from the twin. */
  repoOwned: boolean
  /** Either key is set: Clear has something to remove. */
  isSet: boolean
}

type TzwCalibration = NonNullable<EntityHardwareConfig['component']>['calibration']
const TZW_ZERO = 'twin_zero'
const TZW_DIRECTION = 'twin_direction'
const TZW_KEYS: readonly string[] = [TZW_ZERO, TZW_DIRECTION]
const TZW_MARKS: readonly string[] = TZW_KEYS.map((key) => `component.calibration.values.${key}`)
/** At most 360 degrees, or 10,000 mm, either way. */
const TZW_MAX: Readonly<Record<JointKind, number>> = { revolute: 360, prismatic: 10_000 }
const TZW_CONFLICT: ReadonlySet<number> = new Set([409, 412])
/** A plain decimal number; `Infinity`, hex and the empty field are not one. */
const TZW_NUMBER = /^[-+]?(\d+\.?\d*|\.\d+)([eE][-+]?\d+)?$/

/** `°` for a revolute joint, `mm` for a prismatic one. */
export function twinZeroUnit(kind: JointKind): string {
  return kind === 'revolute' ? TWIN_COPY.zero.unitDeg : TWIN_COPY.zero.unitMm
}

/** The typed zero, or null when it is not a finite number within the joint's bounds. */
export function parseTwinZero(text: string, kind: JointKind): number | null {
  const trimmed = text.trim()
  if (!TZW_NUMBER.test(trimmed)) return null
  const value = Number(trimmed)
  return Number.isFinite(value) && Math.abs(value) <= TZW_MAX[kind] ? value : null
}

/** The calibration with the two keys replaced; a null one is created only to hold a change. */
function tzwCalibration(
  calibration: TzwCalibration,
  change: TwinZeroChange | null
): TzwCalibration {
  if (!calibration && !change) return calibration
  const kept = Object.entries(calibration?.values ?? {}).filter(([key]) => !TZW_KEYS.includes(key))
  const added: Record<string, number> = change
    ? { [TZW_ZERO]: change.zero, [TZW_DIRECTION]: change.direction }
    : {}
  return {
    ...(calibration ?? { owner: 'solus' }),
    values: { ...Object.fromEntries(kept), ...added }
  }
}

/** The config with the two keys set (each marked `user`) or, for null, removed with their marks;
 *  null when the config has no component (none is invented). */
export function withTwinZero(
  config: EntityHardwareConfig,
  change: TwinZeroChange | null
): EntityHardwareConfig | null {
  const component = config.component
  if (!component) return null
  const marks = Object.entries(config.provenance ?? {}).filter(
    ([path]) => !TZW_MARKS.includes(path)
  )
  const added = change ? TZW_MARKS.map((path) => [path, { by: 'user' as const }]) : []
  return {
    ...config,
    component: { ...component, calibration: tzwCalibration(component.calibration, change) },
    provenance: Object.fromEntries([...marks, ...added])
  }
}

/** The part's config, its version, and the zero and direction it holds. Throws as the client does. */
export async function readTwinZero(
  client: MeasureLimitClient,
  projectId: string,
  partId: string
): Promise<TwinZeroRead> {
  const read = await client.get(projectId, partId)
  const calibration = read.config?.component?.calibration
  const values = calibration?.values ?? {}
  const zero = values[TZW_ZERO]
  return {
    version: read.version,
    config: read.config,
    zero: typeof zero === 'number' && Number.isFinite(zero) ? zero : null,
    direction: values[TZW_DIRECTION] === -1 ? -1 : 1,
    repoOwned: calibration?.owner === 'repo',
    isSet: TZW_KEYS.some((key) => key in values)
  }
}

/** Writes the change on the read version; never throws. */
export async function writeTwinZero(
  client: MeasureLimitClient,
  projectId: string,
  partId: string,
  read: TwinZeroRead,
  change: TwinZeroChange | null
): Promise<TwinZeroOutcome> {
  const config = read.config && !read.repoOwned ? withTwinZero(read.config, change) : null
  if (config === null) return 'refused'
  try {
    await client.put(projectId, partId, config, read.version)
    return 'saved'
  } catch (error: unknown) {
    return error instanceof ApiError && TZW_CONFLICT.has(error.status) ? 'conflict' : 'refused'
  }
}
