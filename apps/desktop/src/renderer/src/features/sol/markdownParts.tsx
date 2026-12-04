// The pieces SolMarkdown renders with, kept apart from the component so fast refresh holds
// (react-refresh/only-export-components): the hast text reader, the element map, the citation
// pill (SOLUSDEV-330, `citeText.ts`) and the one URL transform. The security posture is
// Markdown.tsx's header.
import { defaultUrlTransform, type Components } from 'react-markdown'
import remarkGfm from 'remark-gfm'
import { CodeBlock } from './CodeBlock'
import { CiteLink } from './CiteLink'
import { CITE_SCHEME } from './citeText'

export const REMARK_PLUGINS = [remarkGfm]

/** The structural slice of a hast node this module reads. */
interface HastNode {
  readonly type: string
  readonly value?: string
  readonly children?: readonly HastNode[]
}

/** A hast subtree's plain text — what the block shows and copies. */
export function hastText(node: HastNode | undefined): string {
  if (!node) return ''
  if (node.type === 'text') return node.value ?? ''
  return (node.children ?? []).map(hastText).join('')
}

/** Only a pill's own scheme passes besides react-markdown's safe defaults. */
export function urlTransform(url: string): string {
  return url.startsWith(CITE_SCHEME) ? url : defaultUrlTransform(url)
}

export const COMPONENTS: Components = {
  a: ({ href, children }) => <CiteLink href={href}>{children}</CiteLink>,
  img: () => null,
  // A fence's content ends with its newline; the block neither shows nor copies it.
  pre: ({ node }) => <CodeBlock kind="code" text={hastText(node).replace(/\n$/, '')} />
}
