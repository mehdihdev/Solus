/**
 * The Cameras window (SOLUSDEV-330 P5, live-bench.md §6, "Cameras"; ruling 6): two or more camera
 * parts on the bench make one window, `Cameras · N`, with the camera bodies two to a row. Each
 * tile has its part's name and finding tags and its own pick; one camera keeps its own window.
 */
import type { JSX } from 'react'
import { BENCH_COPY } from '../benchCopy.constants'
import type { BenchSpan } from '../benchScreen.types'
import { BenchWindowFrame } from './BenchWindowFrame'
import { CameraBody, type CameraWindowProps } from './CameraWindow'
import { FindingTagStrip } from './FindingTagStrip'

export interface CamerasGroupWindowProps {
  /** One `CameraWindowProps` per camera part, built by the grid as for a lone camera. */
  cameras: readonly CameraWindowProps[]
  span: BenchSpan
  mountedAt: number
}

function CameraTile(props: CameraWindowProps): JSX.Element {
  const { part, findings, onJump } = props
  const tileClass = findings.length > 0 ? 'bench-tile bench-tile--finding' : 'bench-tile'
  return (
    <div className={tileClass} data-bench-tile={part.partId}>
      <div className="bench-tile__head">
        <span className="bench-tile__name">{part.view.name}</span>
        <FindingTagStrip findingIds={findings.map((finding) => finding.id)} onJump={onJump} />
      </div>
      <CameraBody {...props} />
    </div>
  )
}

export function CamerasGroupWindow(props: CamerasGroupWindowProps): JSX.Element {
  const { cameras, span, mountedAt } = props
  const findingIds = [...new Set(cameras.flatMap((c) => c.findings.map((f) => f.id)))]
  return (
    <BenchWindowFrame
      kind="cameras"
      title={BENCH_COPY.camera.group(cameras.length)}
      span={span}
      partIds={cameras.map((c) => c.part.partId)}
      findingIds={findingIds}
      enteredAt={Math.min(...cameras.map((c) => c.part.addedAt))}
      mountedAt={mountedAt}
      onJump={cameras[0]?.onJump}
    >
      <div className="bench-camera-tiles">
        {cameras.map((camera) => (
          <CameraTile key={camera.part.partId} {...camera} />
        ))}
      </div>
    </BenchWindowFrame>
  )
}
