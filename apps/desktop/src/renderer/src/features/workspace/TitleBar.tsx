// SOLUSDEV-235/326 — the window title row. The renderer draws it (main hides the
// native bar: macOS keeps only the traffic lights at the left, Windows overlays
// its caption buttons at the right), so it doubles as the drag region and hosts
// the project pill. Controls inside it opt out of dragging with `.app-no-drag`.
import type { ReactNode } from 'react'
import { getWindowControlsInset } from '../../lib/desktopBridge'
import { controlsPadding } from './windowControls'

export const TITLE_BAR_HEIGHT = 44
const PLAIN_INSET = 14

export function TitleBar({ children }: { children: ReactNode }): React.JSX.Element {
  const inset = getWindowControlsInset()
  return (
    <div
      data-testid="title-bar"
      data-inset={inset}
      className="app-drag"
      style={{
        height: TITLE_BAR_HEIGHT,
        flexShrink: 0,
        display: 'flex',
        alignItems: 'center',
        ...controlsPadding(inset, PLAIN_INSET),
        background: 'var(--bg)',
        borderBottom: '1px solid var(--bd)'
      }}
    >
      <div className="app-no-drag" style={{ display: 'inline-flex', alignItems: 'center' }}>
        {children}
      </div>
    </div>
  )
}
