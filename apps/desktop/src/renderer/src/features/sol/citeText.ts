// SOLUSDEV-330: SOL writes `[entity:<id>]` in its prose as a footnote marker. The chat shows a
// token the server verified AND named (`citations` + `citation_labels` on the message frame) as
// a pill with that name, in place; every other citation-shaped token is dropped from the prose,
// never shown raw. The prose only marks the place: the pill's text and target come from the
// frame (docs/api/API-implementation.md, `message`). A model-written link to the pill scheme is
// defused first, so prose can never mint a pill.
import { createContext } from 'react'

/** The server's citation token shape (`agent/reason.py:_CITATION_RE`). */
const TOKEN = /\[[A-Za-z0-9._/#:-]+:[A-Za-z0-9._/#:-]+\](?!\()/g
/** The link scheme a pill rides through markdown on; `<index>` into the frame's `citations`. Its
 *  per-session nonce means model prose cannot write it, however it escapes the characters. */
export const CITE_SCHEME = `solus-cite-${Array.from(
  crypto.getRandomValues(new Uint8Array(8)),
  (b) => b.toString(16).padStart(2, '0')
).join('')}:`
const MODEL_SCHEME = 'solus-cite:'

/** `text` with markdown's punctuation escaped, so a synced name is only ever literal text. */
function literal(text: string): string {
  return text.replace(/[\\`*_{}[\]()#+\-.!|<>~&]/g, (c) => `\\${c}`)
}

/** `content` with each named, verified token as a pill link and every other token removed. */
export function markCitations(
  content: string,
  citations: readonly string[],
  labels: Readonly<Record<string, string>>
): string {
  const defused = content.split(MODEL_SCHEME).join('solus-cite-')
  return defused
    .replace(TOKEN, (token) => {
      const index = citations.indexOf(token)
      const label = index >= 0 ? labels[token] : undefined
      return label ? `[${literal(label)}](${CITE_SCHEME}${index})` : ''
    })
    .replace(/[ \t]{2,}/g, ' ')
    .replace(/[ \t]+([.,;:!?])/g, '$1')
    .replace(/^[ \t]+|[ \t]+$/gm, '')
}

/** The `citations` index a pill link names, or null for any other href. */
export function citeIndex(href: string | undefined): number | null {
  if (!href?.startsWith(CITE_SCHEME)) return null
  const suffix = href.slice(CITE_SCHEME.length)
  return /^\d{1,4}$/.test(suffix) ? Number(suffix) : null
}

/** SOLUSDEV-330: the reply's verified citations and their graph names, and where a pill leads. */
export interface CitePills {
  readonly citations: readonly string[]
  readonly labels: Readonly<Record<string, string>>
  readonly onFocus?: (token: string) => void
}

export const PillContext = createContext<CitePills | null>(null)
