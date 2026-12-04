// SOLUSDEV-330: a markdown link in SOL's reply — a verified, named citation's pill
// (`citeText.ts`), else the inert dotted text every model link renders as (Markdown.tsx).
import { useContext } from 'react'
import { PillContext, citeIndex } from './citeText'

/** A link: a verified, named citation's pill (`citeText.ts`), else inert dotted text. */
export function CiteLink({
  href,
  children
}: {
  href?: string
  children?: React.ReactNode
}): React.JSX.Element {
  const pills = useContext(PillContext)
  const index = citeIndex(href)
  const token = index === null ? undefined : pills?.citations[index]
  const label = token ? pills?.labels[token] : undefined
  if (!pills || !token || !label) return <span className="sol-md-link">{children}</span>
  const { onFocus } = pills
  return onFocus ? (
    <button type="button" className="sol-cite-pill interactive" onClick={() => onFocus(token)}>
      {label}
    </button>
  ) : (
    <span className="sol-cite-pill">{label}</span>
  )
}
