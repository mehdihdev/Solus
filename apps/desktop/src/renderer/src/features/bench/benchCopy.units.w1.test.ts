// SOLUSDEV-330 W1: the server enforces binary units (512 MiB a recording file, 20 GiB a
// project), so every size the bench's copy names is in MiB or GiB, never MB or GB.
import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { describe, expect, it } from 'vitest'
import { BENCH_COPY } from './benchCopy.constants'

const COPY_FILE = path.join(path.dirname(fileURLToPath(import.meta.url)), 'benchCopy.constants.ts')

describe('BENCH_COPY: sizes in binary units', () => {
  it('names no size in MB or GB anywhere in the copy file', () => {
    const source = fs.readFileSync(COPY_FILE, 'utf8')
    expect(source.match(/\d\s*[MG]B\b/g) ?? []).toEqual([])
  })

  it('says 512 MiB and 20 GiB in the recording refusals and the capped line', () => {
    const copy = BENCH_COPY.recording
    expect(copy.refused.tooLarge).toBe('This file is larger than 512 MiB, the most Solus opens.')
    expect(copy.failed.too_large).toBe('This file is larger than 512 MiB, the most Solus opens.')
    expect(copy.failed.project_cap).toBe('This project holds 20 GiB of recordings, its limit.')
    expect(copy.window.capped).toBe(
      'Only the first 512 MiB of this recording was kept at full rate'
    )
  })
})
