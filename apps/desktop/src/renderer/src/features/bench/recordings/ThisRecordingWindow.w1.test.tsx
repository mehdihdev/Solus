// SOLUSDEV-330 W1 ruling 5: "N topics" counts distinct topics, not channels. A JointState topic
// cut into three joint channels is one topic; a topic is mapped when any of its channels is.
import { cleanup, render, screen } from '@testing-library/react'
import { afterEach, describe, expect, it } from 'vitest'
import type { RecordingChannel, RecordingTopics } from './recordingApi'
import { ThisRecordingWindow } from './ThisRecordingWindow'

function channel(deviceId: string, topic: string, partId: string | null): RecordingChannel {
  return {
    deviceId,
    topic,
    type: 'sensor_msgs/msg/JointState',
    kind: 'scalar',
    count: 10,
    rateHz: 10,
    firstAt: null,
    lastAt: null,
    signals: [],
    reason: null,
    partId
  }
}

function topics(channels: RecordingChannel[]): RecordingTopics {
  return {
    fileName: 'arm.db3',
    format: 'ros2_db3',
    durationMs: 12_000,
    rebased: false,
    channels,
    channelsCut: 0,
    namesRefused: 0,
    messagesLate: 0,
    stop: null,
    judged: 'done',
    unchecked: 0,
    robotHintName: null,
    robotHintOverlap: 0,
    candidates: {}
  }
}

afterEach(cleanup)

describe('ThisRecordingWindow: the topics line', () => {
  it('counts a topic of three joints and one other topic as 2 topics', () => {
    const joints = [
      channel('/joint_states/shoulder', '/joint_states', 'part-arm'),
      channel('/joint_states/elbow', '/joint_states', null),
      channel('/joint_states/wrist', '/joint_states', null)
    ]
    render(<ThisRecordingWindow topics={topics([...joints, channel('/imu', '/imu', null)])} />)
    expect(screen.getByText('2 topics · 1 mapped to parts')).toBeTruthy()
  })

  it('counts a topic once as mapped however many of its channels are mapped', () => {
    const joints = [
      channel('/joint_states/shoulder', '/joint_states', 'part-arm'),
      channel('/joint_states/elbow', '/joint_states', 'part-arm')
    ]
    render(
      <ThisRecordingWindow topics={topics([...joints, channel('/imu', '/imu', 'part-imu')])} />
    )
    expect(screen.getByText('2 topics · 2 mapped to parts')).toBeTruthy()
  })
})
