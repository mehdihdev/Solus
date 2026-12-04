// The git repos linked to each project, for Home's project list (SOLUSDEV-317):
// a project row names its repo under the project name. The same lists name each
// source in the team activity feed (SOLUSDEV-330). There is no team-wide
// sources route, so each project's sources are read ONCE per Home mount (no
// polling — this desktop has 429'd itself before, SOLUSDEV-234); the current
// project's live list overrides its entry in HomeScreen. A failed read leaves
// that project without a line rather than guessing.
import { useEffect, useState } from 'react'
import { listSources, type Source } from '../../lib/api/resources'
import type { SourceLookup } from '../team/activityItems'
import { sourceLabel } from './sourceGroups'
import { useWorkspaceFetchEnabled } from './workspaceOnline'

export interface LinkedRepo {
  /** The source type, which is also its logo key (github, gitlab, …). */
  provider: string
  repo: string
}

export type ReposByProject = Readonly<Record<string, readonly LinkedRepo[]>>

/** The code hosts a repo can link to, and their web origins. */
const REPO_HOSTS: Readonly<Record<string, string>> = {
  github: 'https://github.com',
  gitlab: 'https://gitlab.com'
}

/** `owner/name`, or `group/sub/name` on GitLab: plain path segments only. */
const REPO_PATH = /^[A-Za-z0-9_.-]+(\/[A-Za-z0-9_.-]+)+$/

/** The repo's web page, or null when the host is unknown or the name is not
 *  plainly path-shaped (the name is user-controlled; never build a URL from
 *  anything else). Segments are encoded and `..` is refused. */
export function repoUrl(repo: LinkedRepo): string | null {
  const origin = REPO_HOSTS[repo.provider.toLowerCase()]
  if (!origin || !REPO_PATH.test(repo.repo)) return null
  const parts = repo.repo.split('/')
  if (parts.some((p) => p === '.' || p === '..')) return null
  return `${origin}/${parts.map(encodeURIComponent).join('/')}`
}

/** A source names a repo when its config carries a non-empty `repo`. */
export function linkedRepos(sources: readonly Source[]): LinkedRepo[] {
  return sources.flatMap((s) => {
    const repo = s.config['repo']
    return typeof repo === 'string' && repo.length > 0 ? [{ provider: s.type, repo }] : []
  })
}

export type SourcesByProject = Readonly<Record<string, readonly Source[]>>

/** Each project's repo lines, from its source list. */
export function reposByProject(lists: SourcesByProject): ReposByProject {
  return Object.fromEntries(
    Object.entries(lists).map(([id, sources]) => [id, linkedRepos(sources)])
  )
}

/** Source id → display name and type, for naming syncs in activity (SOLUSDEV-330). */
export function sourceLookupOf(sources: readonly Source[]): SourceLookup {
  return Object.fromEntries(sources.map((s) => [s.id, { name: sourceLabel(s), type: s.type }]))
}

/** Each project's sources, read once per set of projects; a failed read is left out. */
export function useProjectSourceLists(projectIds: readonly string[]): SourcesByProject {
  const fetchEnabled = useWorkspaceFetchEnabled()
  const [lists, setLists] = useState<SourcesByProject>({})
  // A stable key: re-read only when the SET of projects changes.
  const key = [...projectIds].sort().join(',')

  useEffect(() => {
    if (!fetchEnabled || key === '') return
    let stale = false
    void Promise.all(
      key.split(',').map(async (id) => {
        try {
          return [id, await listSources(id)] as const
        } catch {
          return null
        }
      })
    ).then((rows) => {
      if (stale) return
      setLists(Object.fromEntries(rows.filter((r) => r !== null)))
    })
    return () => {
      stale = true
    }
  }, [fetchEnabled, key])

  return fetchEnabled ? lists : {}
}
