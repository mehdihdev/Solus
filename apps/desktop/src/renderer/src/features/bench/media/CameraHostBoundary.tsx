/**
 * The camera host's own silent boundary (SOLUSDEV-330 P5b round 2, R4 ruling 5). A render error
 * below it is reported once (surface `bench`) and draws nothing. When `resetKey` changes (the
 * bench's next visit, `cameraHostStore.visit`), a boundary that caught an error clears it and
 * draws its children again; one that caught none does nothing, so a healthy capture under it is
 * never remounted (it would open the camera a second time). It remembers the key that was current
 * when it caught, so an error first thrown in the render that brings a new key is held until the
 * key after it (round 3, R6 ruling 5). `onCaught` hears of each caught error in the commit, before
 * the effects of the children it took away are cleaned up (R6 ruling 6). The shared
 * `ErrorBoundary` has no such reset, and is the shell's.
 */
import { Component, type ErrorInfo, type ReactNode } from 'react'
import { appErrorReporter } from '../../../lib/errors/appErrorReporter'
import type { ErrorReporter } from '../../../lib/errors/errorReporter'

export interface CameraHostBoundaryProps {
  /** A new value clears a caught error. */
  resetKey: number
  children: ReactNode
  reporter?: Pick<ErrorReporter, 'report'>
  /** Told of each caught error, from `componentDidCatch`. */
  onCaught?: () => void
}

interface CameraHostBoundaryState {
  caught: boolean
  /** The reset key that was current when the error was caught; null until it is known. */
  caughtAt: number | null
}

const CLEAR: CameraHostBoundaryState = { caught: false, caughtAt: null }

export class CameraHostBoundary extends Component<
  CameraHostBoundaryProps,
  CameraHostBoundaryState
> {
  state: CameraHostBoundaryState = CLEAR

  static getDerivedStateFromError(): Partial<CameraHostBoundaryState> {
    return { caught: true, caughtAt: null }
  }

  // Runs again right after a catch with the props of that render: the key is noted then.
  static getDerivedStateFromProps(
    props: CameraHostBoundaryProps,
    state: CameraHostBoundaryState
  ): Partial<CameraHostBoundaryState> | null {
    if (!state.caught) return null
    if (state.caughtAt === null) return { caughtAt: props.resetKey }
    return props.resetKey === state.caughtAt ? null : CLEAR
  }

  componentDidCatch(error: unknown, info: ErrorInfo): void {
    const reporter = this.props.reporter ?? appErrorReporter
    const componentStack = info.componentStack ?? undefined
    reporter.report(error, { origin: 'render', surface: 'bench', componentStack })
    this.props.onCaught?.()
  }

  render(): ReactNode {
    return this.state.caught ? null : this.props.children
  }
}
