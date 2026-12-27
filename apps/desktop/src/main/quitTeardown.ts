/** The `before-quit` handler: hold every quit while the one teardown runs, then
 *  quit for real. Pure; index.ts supplies what to tear down. */
export function createQuitTeardown(
  run: () => Promise<unknown>,
  quit: () => void
): (event: { preventDefault(): void }) => void {
  let phase: 'idle' | 'running' | 'done' = 'idle'
  const finish = (): void => {
    phase = 'done'
    quit()
  }
  return (event) => {
    if (phase === 'done') return
    event.preventDefault()
    if (phase === 'running') return
    phase = 'running'
    run().then(finish, finish)
  }
}
