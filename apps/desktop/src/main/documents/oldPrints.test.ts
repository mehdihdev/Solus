// @vitest-environment node
import { mkdir, mkdtemp, readdir, rm, symlink, utimes, writeFile } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { afterEach, beforeEach, expect, it } from 'vitest'
import { removeOldPrints } from './oldPrints'

let root = ''
beforeEach(async () => {
  root = await mkdtemp(join(tmpdir(), 'old-prints-test-'))
})
afterEach(() => rm(root, { recursive: true, force: true }))

it('removes only its own old folders and follows no link', async () => {
  const day = new Date(Date.now() - 24 * 3600_000)
  for (const name of ['solus-print-old', 'solus-print-new', 'other']) {
    await mkdir(join(root, name))
    await writeFile(join(root, name, 'report.pdf'), 'x')
  }
  await symlink(join(root, 'other'), join(root, 'solus-print-link'))
  await utimes(join(root, 'solus-print-old'), day, day)
  await utimes(join(root, 'other'), day, day)
  await removeOldPrints(root)
  expect((await readdir(root)).sort()).toEqual(['other', 'solus-print-link', 'solus-print-new'])
  expect(await readdir(join(root, 'other'))).toEqual(['report.pdf'])
})
