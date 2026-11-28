// The Workspace CAD node panel's words (SOLUSDEV-330 P8-19, spec 1.17; docs/wireflows/workspace.md
// "CAD node panel"). Exact; the panel reads every sentence it shows from here.
export const CAD_NODE_COPY = {
  label: { assembly: 'CAD · ASSEMBLY', part: 'CAD · PART' },
  liveBench: 'Live Bench',
  show: 'Show on Live Bench',
  showLine:
    'Shows this node as the twin. Parts with hardware on the bench go live and the rest stay grey. Nothing is loaded or uploaded.',
  inside: (n: number): string => `Inside · ${n}`,
  counts: (bodies: number, joints: number): string =>
    `${bodies} ${bodies === 1 ? 'body' : 'bodies'} · ${joints} ${joints === 1 ? 'joint' : 'joints'}`,
  /** Never used for a card; a panel list may say so. */
  insideMore: (n: number): string => `and ${n} more in the Workspace`,
  linkedJoint: 'joint · linked to hardware',
  neighbourhoodFailed: 'Could not load the neighbourhood.'
} as const
