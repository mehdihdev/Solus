/**
 * The robot recording routes (SOLUSDEV-330 P10, spec 1.13 R1 to R4) through the typed client: the
 * bearer and the envelope come from `lib/api/client.ts`, a refusal rejects with the envelope's
 * `ApiError` (`no_robot_link`, `no_robot_recording`, `pull_in_flight`, `not_pulling`,
 * `rate_limited`, `streamer_missing`, `source_unavailable`, 404), and every answer is decoded
 * strictly by `robotLinkWire.ts`. Nothing here deletes without the caller's confirm (P10-25 asks).
 */
import { api, type ApiClient } from '../../../lib/api/client'
import {
  decodePullAnswer,
  decodeRemovedAnswer,
  decodeRobotRecordings,
  type RobotPullState,
  type RobotRecordings
} from './robotLinkWire'

const benchPath = (projectId: string): string => `/projects/${encodeURIComponent(projectId)}/bench`
const robotCopyPath = (projectId: string, runId: string): string =>
  `${benchPath(projectId)}/runs/${encodeURIComponent(runId)}/robot-recording`

/** R1: the session's leftover recordings on its robot computers, and the rest counted. */
export async function listRobotRecordings(
  projectId: string,
  sessionId: string,
  client: ApiClient = api
): Promise<RobotRecordings> {
  const path = `${benchPath(projectId)}/sessions/${encodeURIComponent(sessionId)}/robot-recordings`
  return decodeRobotRecordings(await client.request<unknown>(path))
}

/** R2: starts pulling a run's robot copy (no body); answers the pull's state. */
export async function pullRobotRecording(
  projectId: string,
  runId: string,
  client: ApiClient = api
): Promise<RobotPullState> {
  const path = `${robotCopyPath(projectId, runId)}/pull`
  return decodePullAnswer(await client.request<unknown>(path, { method: 'POST' }))
}

/** R3: cancels a run's pull; answers the pull's state. */
export async function cancelRobotPull(
  projectId: string,
  runId: string,
  client: ApiClient = api
): Promise<RobotPullState> {
  const path = `${robotCopyPath(projectId, runId)}/cancel`
  return decodePullAnswer(await client.request<unknown>(path, { method: 'POST' }))
}

/** R4: deletes a run's copy on the robot computer, once the person confirmed; answers the segments removed. */
export async function deleteRobotRecording(
  projectId: string,
  runId: string,
  client: ApiClient = api
): Promise<number> {
  const path = robotCopyPath(projectId, runId)
  return decodeRemovedAnswer(await client.request<unknown>(path, { method: 'DELETE' }))
}
