// SOLUSDEV-330 P2-21: a sweep over the bench folder (live-bench.md §5, §13; the security rules of
// the root CLAUDE.md). Colours come from CSS variables only; the narrow widths are container
// queries on the bench column, never viewport queries; whatever animates has a reduced-motion
// block; and nothing on the bench renders markup from a name, a headline or model output.
import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { describe, expect, it } from 'vitest'

const BENCH_DIR = path.dirname(fileURLToPath(import.meta.url))
const THIS_FILE = path.basename(fileURLToPath(import.meta.url))
/** The one stylesheet from before the rebuild: kept for the finding card, the run evidence, the
 *  scene panel and the Live Bench widget. */
const OLD_SHEET = 'bench.css'

function filesUnder(dir: string, keep: (name: string) => boolean): string[] {
  return fs.readdirSync(dir, { withFileTypes: true }).flatMap((entry) => {
    const full = path.join(dir, entry.name)
    if (entry.isDirectory()) return filesUnder(full, keep)
    return keep(entry.name) ? [full] : []
  })
}

const rel = (file: string): string => path.relative(BENCH_DIR, file).split(path.sep).join('/')
const read = (file: string): string => fs.readFileSync(file, 'utf8')
/** Comments say things like "no #hex"; only the rules are swept. */
const rules = (css: string): string => css.replace(/\/\*[\s\S]*?\*\//g, '')

const SHEETS = filesUnder(BENCH_DIR, (name) => name.endsWith('.css') && name !== OLD_SHEET)
const SOURCES = filesUnder(BENCH_DIR, (name) => /\.tsx?$/.test(name) && name !== THIS_FILE)

const sheet = (name: string): string => rules(read(path.join(BENCH_DIR, name)))
/** The files among `files` whose text matches `pattern`, as paths inside the bench folder. */
const matching = (files: readonly string[], pattern: RegExp, strip = false): string[] =>
  files.filter((file) => pattern.test(strip ? rules(read(file)) : read(file))).map(rel)

describe('the bench stylesheets', () => {
  it('finds the stylesheets of every bench folder', () => {
    expect(SHEETS.map(rel).sort()).toEqual([
      'addmenu/benchAddMenu.css',
      'benchScreen.css',
      'findings/findingTag.css',
      'header/benchHeader.css',
      'looks/looks.css',
      'panels/benchPanels.css',
      'sessions/recordedSession.css',
      'sessionsbar/benchSessionsBar.css',
      'windows/benchWindows.css'
    ])
  })

  it('take every colour from a CSS variable: no hex colour, no rgb() literal', () => {
    expect(matching(SHEETS, /#[0-9a-fA-F]{3,8}\b/, true)).toEqual([])
    expect(matching(SHEETS, /\brgba?\(/, true)).toEqual([])
  })

  it('never follow the width of the app window', () => {
    expect(matching(SHEETS, /@media\s*\(\s*max-width/, true)).toEqual([])
  })

  it('make the bench column the container the grid measures', () => {
    expect(sheet('benchScreen.css')).toMatch(/container:\s*bench\s*\/\s*inline-size/)
  })

  it('keep both narrow-width rules on the bench column', () => {
    const panels = sheet('panels/benchPanels.css')
    expect(panels.match(/@container bench\b/g)).toHaveLength(2)
    expect(panels).toMatch(/@container bench \(width < 720px\)/)
    expect(panels).toMatch(/@container bench \(width < 560px\)/)
  })

  it('give every stylesheet that animates a reduced-motion block', () => {
    const animated = SHEETS.filter((file) => /\b(animation|transition)\b/.test(rules(read(file))))
    expect(animated.length).toBeGreaterThan(0)
    const without = animated.filter((file) => !/prefers-reduced-motion/.test(read(file)))
    expect(without.map(rel)).toEqual([])
  })

  it('the old stylesheet has no viewport rule left either', () => {
    expect(sheet(OLD_SHEET)).not.toMatch(/@media\s*\(\s*max-width/)
  })
})

describe('the bench sources', () => {
  it('sweep every folder of the bench', () => {
    const folders = new Set(SOURCES.map((file) => rel(file).split('/')[0]))
    for (const folder of ['actions', 'addmenu', 'data', 'findings', 'header', 'layout', 'panels'])
      expect(folders).toContain(folder)
    for (const folder of ['runs', 'scene', 'sessionsbar', 'sol', 'windows'])
      expect(folders).toContain(folder)
  })

  it('never set markup from a string', () => {
    expect(matching(SOURCES, /dangerouslySetInnerHTML/)).toEqual([])
    expect(matching(SOURCES, /\binnerHTML\b/)).toEqual([])
  })

  it('import no markdown renderer', () => {
    const renderer =
      /(?:from|import)\s*\(?\s*['"][^'"]*(?:markdown|remark|rehype|marked)[^'"]*['"]/i
    expect(matching(SOURCES, renderer)).toEqual([])
  })
})
