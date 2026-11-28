// SOLUSDEV-330 P5C-03: this computer's camera list, read from sysfs as
// onboarding's lister reads it (livebench/hardware/cameras.py). Every tree is
// built under a tmp dir, the parity tree included (it mirrors `build_sysfs` in
// livebench/tests/lb_cameras_test.py); no test reads the real /sys or opens a
// device. Real sysfs paths hold ':' and symlinks, so the tree tests skip on
// Windows, as onboarding's do.
import { mkdirSync, mkdtempSync, rmSync, symlinkSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { dirname, join, relative } from 'node:path'
import { afterEach, describe, expect, it } from 'vitest'
import {
  CP_ATTR_BYTES,
  CP_BINDINGS_MAX,
  CP_CAMERAS_MAX,
  CP_NAME_MAX,
  CP_NODES_MAX,
  CP_SERIAL_BYTES,
  answerOf,
  claimsOf,
  nodeSysfs,
  parseAsk,
  readCameraFacts,
  type SysfsReader
} from './cameraPorts'

const cptOnLinuxPaths = describe.skipIf(process.platform === 'win32')

interface CptCam {
  /** The USB device's directory under `devices/`; its base name is the port. */
  usb: string
  nodes: number[]
  name?: string
  serial?: string
  vid?: string
  pid?: string
}

const cptDirs: string[] = []

afterEach(() => {
  for (const dir of cptDirs.splice(0)) rmSync(dir, { recursive: true, force: true })
})

function cptTmp(): string {
  const dir = mkdtempSync(join(tmpdir(), 'solus-p5c03-'))
  cptDirs.push(dir)
  return dir
}

function cptLink(root: string, node: number, target: string): void {
  const link = join(root, 'class/video4linux', `video${node}`)
  mkdirSync(dirname(link), { recursive: true })
  symlinkSync(relative(dirname(link), target), link)
}

function cptAddCam(root: string, cam: CptCam): void {
  const usb = join(root, 'devices', cam.usb)
  mkdirSync(usb, { recursive: true })
  writeFileSync(join(usb, 'idVendor'), `${cam.vid ?? '046d'}\n`)
  writeFileSync(join(usb, 'idProduct'), `${cam.pid ?? '0825'}\n`)
  if (cam.serial !== undefined) writeFileSync(join(usb, 'serial'), `${cam.serial}\n`)
  const port = cam.usb.slice(cam.usb.lastIndexOf('/') + 1)
  cam.nodes.forEach((node, i) => {
    const dir = join(usb, `${port}:1.0/video4linux/video${node}`)
    mkdirSync(dir, { recursive: true })
    const name = cam.name ?? 'Desk Cam'
    writeFileSync(join(dir, 'index'), `${i}\n`)
    writeFileSync(join(dir, 'name'), i === 0 ? `${name}\n` : `${name} (metadata)\n`)
    cptLink(root, node, dir)
  })
}

function cptTree(cams: CptCam[]): string {
  const root = join(cptTmp(), 'sys')
  mkdirSync(join(root, 'class/video4linux'), { recursive: true })
  for (const cam of cams) cptAddCam(root, cam)
  return root
}

async function cptAnswer(root: string, bindings: string[]): Promise<unknown> {
  return answerOf(await readCameraFacts(nodeSysfs, root), bindings)
}

/** Wraps a reader and records every call (path and byte bound). */
function cptCounting(inner: SysfsReader): {
  fs: SysfsReader
  calls: { op: string; path: string; max?: number }[]
} {
  const calls: { op: string; path: string; max?: number }[] = []
  return {
    calls,
    fs: {
      list: (dir) => (calls.push({ op: 'list', path: dir }), inner.list(dir)),
      resolve: (path) => (calls.push({ op: 'resolve', path }), inner.resolve(path)),
      read: (path, max) => (calls.push({ op: 'read', path, max }), inner.read(path, max)),
      isFile: (path) => (calls.push({ op: 'isFile', path }), inner.isFile(path))
    }
  }
}

const DESK: CptCam = { usb: 'pci0000:00/usb1/1-2', nodes: [0, 1], serial: 'SN123' }

cptOnLinuxPaths('readCameraFacts and answerOf', () => {
  it('lists one serial camera with its label and port, never its serial', async () => {
    const root = cptTree([DESK])
    const facts = await readCameraFacts(nodeSysfs, root)
    expect(facts).toHaveLength(1)
    const answer = answerOf(facts, ['SN123'])
    expect(answer).toEqual({
      ok: true,
      cameras: [{ label: 'Desk Cam (046d:0825)', port: '1-2', claims: [0], sameLabel: 1 }],
      unclaimed: 0
    })
    expect(JSON.stringify(answer)).not.toContain('SN123')
  })

  it('answers twins on two ports by port, and both by their shared serial', async () => {
    const root = cptTree([
      { usb: 'pci0000:00/usb3/3-2.1', nodes: [2], name: 'Twin', serial: 'SAMESER' },
      { usb: 'pci0000:00/usb3/3-2.2', nodes: [3], name: 'Twin', serial: 'SAMESER' }
    ])
    expect(await cptAnswer(root, ['port-3-2.1', 'port-3-2.2', 'SAMESER'])).toEqual({
      ok: true,
      cameras: [
        { label: 'Twin (046d:0825)', port: '3-2.1', claims: [0, 2], sameLabel: 2 },
        { label: 'Twin (046d:0825)', port: '3-2.2', claims: [1, 2], sameLabel: 2 }
      ],
      unclaimed: 0
    })
  })

  it('does not answer a port binding for a camera moved to another port', async () => {
    const root = cptTree([{ usb: 'pci0000:00/usb1/1-4', nodes: [0] }])
    expect(await cptAnswer(root, ['port-1-3'])).toEqual({ ok: true, cameras: [], unclaimed: 1 })
  })

  it('still answers a serial binding for a camera moved to another port', async () => {
    const root = cptTree([{ ...DESK, usb: 'pci0000:00/usb1/1-7' }])
    expect(await cptAnswer(root, ['SN123'])).toEqual({
      ok: true,
      cameras: [{ label: 'Desk Cam (046d:0825)', port: '1-7', claims: [0], sameLabel: 1 }],
      unclaimed: 0
    })
  })

  it('answers no cameras for an empty and for a missing video4linux directory', async () => {
    const none = { ok: true, cameras: [], unclaimed: 0 }
    expect(await cptAnswer(cptTree([]), ['SN123'])).toEqual(none)
    expect(await cptAnswer(cptTmp(), ['SN123'])).toEqual(none)
  })

  it('never names a camera no asked binding claims', async () => {
    const root = cptTree([
      DESK,
      { usb: 'pci0000:00/usb1/1-9', nodes: [4], name: 'Hidden Eye', serial: 'OTHER9' }
    ])
    const answer = await cptAnswer(root, ['SN123'])
    expect(answer).toEqual({
      ok: true,
      cameras: [{ label: 'Desk Cam (046d:0825)', port: '1-2', claims: [0], sameLabel: 1 }],
      unclaimed: 1
    })
    const text = JSON.stringify(answer)
    for (const hidden of ['1-9', 'Hidden Eye', 'OTHER9']) expect(text).not.toContain(hidden)
  })
})

cptOnLinuxPaths('readCameraFacts: hostile text', () => {
  it('reads a hostile name as one clean bounded line', async () => {
    const name = `Evil\u001b[31m <b>x</b>${'x'.repeat(200)}\nsecond line`
    const [fact] = await readCameraFacts(nodeSysfs, cptTree([{ ...DESK, name }]))
    expect(fact.name.length).toBeLessThanOrEqual(CP_NAME_MAX)
    expect(fact.name).not.toMatch(/\p{C}/u)
    expect(fact.name.startsWith('Evil[31m <b>x</b>')).toBe(true)
  })

  it.each([
    ['an escape', 'SN\u001bX'],
    ['a space', 'SN X'],
    ['the port prefix', 'port-9-9'],
    ['129 characters', 'S'.repeat(129)]
  ])('reads a serial with %s as no serial', async (_label, serial) => {
    const [fact] = await readCameraFacts(nodeSysfs, cptTree([{ ...DESK, serial }]))
    expect(fact.serial).toBeNull()
    expect(claimsOf(fact, [serial])).toEqual([])
  })

  it('gives no label when the vendor id is not four hex digits', async () => {
    const root = cptTree([{ ...DESK, vid: 'zzzz' }])
    expect(await cptAnswer(root, ['SN123'])).toEqual({
      ok: true,
      cameras: [{ label: null, port: '1-2', claims: [0], sameLabel: 1 }],
      unclaimed: 0
    })
  })

  it('skips a camera whose USB directory is not a port path', async () => {
    const root = cptTree([{ usb: 'pci0000:00/usb3', nodes: [0], serial: 'SN123' }])
    expect(await readCameraFacts(nodeSysfs, root)).toEqual([])
  })

  it('does not read a name that links outside the root', async () => {
    const root = cptTree([DESK])
    const outside = join(cptTmp(), 'secret')
    writeFileSync(outside, 'SECRET TEXT\n')
    const nameFile = join(root, 'devices/pci0000:00/usb1/1-2/1-2:1.0/video4linux/video0/name')
    rmSync(nameFile)
    symlinkSync(outside, nameFile)
    const facts = await readCameraFacts(nodeSysfs, root)
    expect(JSON.stringify(facts)).not.toContain('SECRET')
    expect(answerOf(facts, ['SN123'])).toMatchObject({ cameras: [{ label: null }] })
  })
})

cptOnLinuxPaths('readCameraFacts: bounds', () => {
  it('resolves at most 64 of 70 nodes, the lowest first', async () => {
    const nodes = Array.from({ length: 70 }, (_, i) => i)
    const counting = cptCounting(nodeSysfs)
    const root = cptTree([{ ...DESK, nodes }])
    const facts = await readCameraFacts(counting.fs, root)
    const linked = counting.calls.filter((c) => c.op === 'resolve' && c.path.includes('/class/'))
    expect(linked.filter((c) => /\/video\d+$/.test(c.path)).length).toBe(CP_NODES_MAX)
    expect(facts.map((f) => f.lowest)).toEqual([0])
  })

  it('resolves at most 64 links of a class directory holding 10,000 names', async () => {
    const counting = cptCounting({
      list: async () => Array.from({ length: 10_000 }, (_, i) => `video${9_999 - i}`),
      resolve: async (path) => (path === '/s' ? '/s' : null),
      read: async () => null,
      isFile: async () => false
    })
    expect(await readCameraFacts(counting.fs, '/s')).toEqual([])
    expect(counting.calls.filter((c) => c.op === 'resolve').length).toBeLessThanOrEqual(65)
  })

  it('keeps at most 16 of 20 cameras, ordered by their lowest node', async () => {
    const cams = Array.from({ length: 20 }, (_, i) => ({
      usb: `pci0000:00/usb1/1-${i + 1}`,
      nodes: [i]
    }))
    const facts = await readCameraFacts(nodeSysfs, cptTree(cams))
    expect(facts.map((f) => f.lowest)).toEqual(Array.from({ length: CP_CAMERAS_MAX }, (_, i) => i))
  })

  it('reads every attribute with at most 256 bytes but the serial, also a 10 KB name', async () => {
    const counting = cptCounting(nodeSysfs)
    const [fact] = await readCameraFacts(
      counting.fs,
      cptTree([{ ...DESK, name: 'n'.repeat(10_240) }])
    )
    const reads = counting.calls.filter((c) => c.op === 'read')
    const bound = (path: string): number =>
      path.endsWith('/serial') ? CP_SERIAL_BYTES : CP_ATTR_BYTES
    expect(reads.length).toBeGreaterThan(0)
    expect(reads.every((c) => c.max === bound(c.path))).toBe(true)
    expect(fact.name.length).toBeLessThanOrEqual(CP_NAME_MAX)
  })

  it('reads at most the bound from a 1 MiB file', async () => {
    const file = join(cptTmp(), 'big')
    writeFileSync(file, 'b'.repeat(1024 * 1024))
    expect((await nodeSysfs.read(file, CP_ATTR_BYTES))?.length).toBe(CP_ATTR_BYTES)
  })

  it('skips a class link resolving outside the root', async () => {
    const root = cptTree([])
    const elsewhere = cptTree([DESK])
    const target = join(elsewhere, 'devices/pci0000:00/usb1/1-2/1-2:1.0/video4linux/video0')
    symlinkSync(target, join(root, 'class/video4linux/video0'))
    expect(await readCameraFacts(nodeSysfs, root)).toEqual([])
  })

  it('skips a node with no USB device above it (a platform camera)', async () => {
    const root = cptTree([DESK])
    const platform = join(root, 'devices/platform/vivid.0/video4linux/video9')
    mkdirSync(platform, { recursive: true })
    writeFileSync(join(platform, 'name'), 'Virtual Camera\n')
    cptLink(root, 9, platform)
    expect((await readCameraFacts(nodeSysfs, root)).map((f) => f.lowest)).toEqual([0])
  })
})

/** The five USB cameras and one platform node of onboarding's `build_sysfs`. */
function cptOnboardingTree(): string {
  const usb3 = 'pci0000:00/usb3'
  const root = cptTree([
    { usb: `${usb3}/3-1.2`, nodes: [0, 1], serial: 'CAMSER01', name: 'Desk Cam: Desk Cam' },
    { usb: `${usb3}/3-1.3`, nodes: [2], name: 'Bench Cam' },
    { usb: `${usb3}/3-2.1`, nodes: [3], serial: 'SAMESER', name: 'Twin' },
    { usb: `${usb3}/3-2.2`, nodes: [4], serial: 'SAMESER', name: 'Twin' },
    {
      usb: `${usb3}/3-1.5`,
      nodes: [6],
      serial: 'HOSTILE1',
      name: `Evil\x1b[31m Cam\nsecond line ${'x'.repeat(200)}`
    }
  ])
  const platform = join(root, 'devices/platform/vivid.0/video4linux/video9')
  mkdirSync(platform, { recursive: true })
  writeFileSync(join(platform, 'name'), 'Virtual Camera\n')
  cptLink(root, 9, platform)
  return root
}

cptOnLinuxPaths('readCameraFacts: parity with onboarding', () => {
  const ONBOARDED: [string, string][] = [
    ['CAMSER01', '3-1.2'],
    ['port-3-1.3', '3-1.3'],
    ['port-3-2.1', '3-2.1'],
    ['port-3-2.2', '3-2.2'],
    ['HOSTILE1', '3-1.5']
  ]

  it('claims for each onboarded binding exactly the camera onboarding gave it', async () => {
    const facts = await readCameraFacts(nodeSysfs, cptOnboardingTree())
    expect(facts.map((f) => f.port)).toEqual(['3-1.2', '3-1.3', '3-2.1', '3-2.2', '3-1.5'])
    for (const [binding, port] of ONBOARDED) {
      const claimed = facts.filter((f) => claimsOf(f, [binding]).length > 0)
      expect(claimed.map((f) => f.port)).toEqual([port])
    }
    expect(facts.some((f) => f.lowest === 9)).toBe(false)
    expect(facts.find((f) => f.port === '3-1.5')?.name).toBe('Evil[31m Cam')
  })
})

describe('nodeSysfs', () => {
  it('answers missing paths without throwing', async () => {
    const gone = join(cptTmp(), 'gone')
    expect(await nodeSysfs.list(gone)).toEqual([])
    expect(await nodeSysfs.resolve(gone)).toBeNull()
    expect(await nodeSysfs.read(gone, CP_ATTR_BYTES)).toBeNull()
    expect(await nodeSysfs.isFile(gone)).toBe(false)
  })

  it('tells a file from a directory', async () => {
    const dir = cptTmp()
    writeFileSync(join(dir, 'f'), 'x')
    expect(await nodeSysfs.isFile(join(dir, 'f'))).toBe(true)
    expect(await nodeSysfs.isFile(dir)).toBe(false)
    expect(await nodeSysfs.list(dir)).toEqual(['f'])
  })
})

cptOnLinuxPaths('review round 1: labels, the serial bound, cameras with one label', () => {
  // 100 three-byte characters: 300 bytes, which onboarding's `_serial_of` reads whole and binds
  const LONG = '码'.repeat(100)

  it('counts cameras whose labels differ only in whitespace runs as one label (finding 1)', async () => {
    const root = cptTree([
      { usb: 'pci0000:00/usb1/1-2', nodes: [0], name: 'Cam  X', serial: 'S1' },
      { usb: 'pci0000:00/usb1/1-3', nodes: [1], name: 'Cam X ', serial: 'S2' }
    ])
    const answer = await cptAnswer(root, ['S1'])
    expect(answer).toEqual({
      ok: true,
      cameras: [{ label: 'Cam  X (046d:0825)', port: '1-2', claims: [0], sameLabel: 2 }],
      unclaimed: 1
    })
  })

  it('sends the name "Cam " as the label Chromium shows with one space less (finding 1)', async () => {
    for (const name of ['Cam ', 'Cam \u0001']) {
      const root = cptTree([{ usb: 'pci0000:00/usb1/1-2', nodes: [0], name, serial: 'S1' }])
      expect(await cptAnswer(root, ['S1'])).toMatchObject({
        cameras: [{ label: 'Cam (046d:0825)', sameLabel: 1 }]
      })
    }
  })

  it('reads a 300-byte non-ASCII serial whole and claims its binding (finding 3)', async () => {
    const counting = cptCounting(nodeSysfs)
    const root = cptTree([{ ...DESK, serial: LONG }])
    const [fact] = await readCameraFacts(counting.fs, root)
    expect(fact.serial).toBe(LONG)
    expect(claimsOf(fact, [LONG])).toEqual([0])
    const serialRead = counting.calls.find((c) => c.op === 'read' && c.path.endsWith('/serial'))
    expect(serialRead?.max).toBe(CP_SERIAL_BYTES)
  })

  it('reads a serial that fills its bound as no serial, never a cut one (finding 3)', async () => {
    const serial = '码'.repeat(Math.ceil(CP_SERIAL_BYTES / 3))
    const [fact] = await readCameraFacts(nodeSysfs, cptTree([{ ...DESK, serial }]))
    expect(fact.serial).toBeNull()
    const padded = `${'S'.repeat(10)}${' '.repeat(CP_SERIAL_BYTES)}`
    const [second] = await readCameraFacts(nodeSysfs, cptTree([{ ...DESK, serial: padded }]))
    expect(second.serial).toBeNull()
  })

  it('reads a serial of two lines as no serial, as onboarding does (finding 3)', async () => {
    const [fact] = await readCameraFacts(nodeSysfs, cptTree([{ ...DESK, serial: 'SN1\nSN2' }]))
    expect(fact.serial).toBeNull()
    expect(claimsOf(fact, ['SN1'])).toEqual([])
  })

  it('counts an unclaimed identical twin in sameLabel and names nothing of it (finding 6)', async () => {
    const root = cptTree([
      { usb: 'pci0000:00/usb1/1-2', nodes: [0], name: 'Twin', serial: 'SER1' },
      { usb: 'pci0000:00/usb1/1-9', nodes: [2], name: 'Twin', serial: 'SER2' },
      { usb: 'pci0000:00/usb1/1-4', nodes: [4], name: 'Other', serial: 'SER3' }
    ])
    const answer = await cptAnswer(root, ['SER1'])
    expect(answer).toEqual({
      ok: true,
      cameras: [{ label: 'Twin (046d:0825)', port: '1-2', claims: [0], sameLabel: 2 }],
      unclaimed: 2
    })
    const text = JSON.stringify(answer)
    for (const hidden of ['1-9', '1-4', 'SER2', 'SER3', 'Other']) expect(text).not.toContain(hidden)
  })

  it('answers a guessed port binding with that camera only (ruling 2, pinned)', async () => {
    const root = cptTree([
      { usb: 'pci0000:00/usb1/1-2', nodes: [0], name: 'A Cam' },
      { usb: 'pci0000:00/usb1/1-3', nodes: [1], name: 'B Cam' }
    ])
    expect(await cptAnswer(root, ['port-1-2'])).toEqual({
      ok: true,
      cameras: [{ label: 'A Cam (046d:0825)', port: '1-2', claims: [0], sameLabel: 1 }],
      unclaimed: 1
    })
  })
})

cptOnLinuxPaths('review round 2: the strip of onboarding, a cut list', () => {
  it.each([
    ['a trailing \\x1f', 'SN1\u001f'],
    ['a leading \\x1c', '\u001cSN1'],
    ['a trailing \\x85', 'SN1\u0085']
  ])('strips %s as Python str.strip() does and claims SN1 (finding 4)', async (_n, serial) => {
    const root = cptTree([{ ...DESK, serial }])
    expect(await cptAnswer(root, ['SN1'])).toMatchObject({ cameras: [{ claims: [0] }] })
  })

  it('keeps a leading U+FEFF as Python does: no serial, claims nothing (finding 4)', async () => {
    const root = cptTree([{ ...DESK, serial: '﻿SN1' }])
    expect(await cptAnswer(root, ['SN1'])).toEqual({ ok: true, cameras: [], unclaimed: 1 })
  })

  it('still reads a control character inside a serial as no serial (finding 4)', async () => {
    const [fact] = await readCameraFacts(nodeSysfs, cptTree([{ ...DESK, serial: 'S\u0001N1' }]))
    expect(fact.serial).toBeNull()
  })

  it('a twin past the 16-camera cut makes the claimed camera ask (finding 5)', async () => {
    const cams: CptCam[] = Array.from({ length: CP_CAMERAS_MAX + 1 }, (_, i) => ({
      usb: `pci0000:00/usb1/1-${i + 1}`,
      nodes: [i],
      name: i === 0 || i === CP_CAMERAS_MAX ? 'Twin' : `Other ${i}`,
      serial: `SER${i}`
    }))
    const answer = await cptAnswer(cptTree(cams), ['SER0'])
    expect(answer).toMatchObject({ ok: true, cameras: [{ claims: [0], sameLabel: 2 }] })
  })

  it('a twin past the 64-node cut makes the claimed camera ask (finding 5)', async () => {
    const filler = Array.from({ length: CP_NODES_MAX - 1 }, (_, i) => i + 1)
    const root = cptTree([
      { usb: 'pci0000:00/usb1/1-1', nodes: [0], name: 'Twin', serial: 'SER0' },
      { usb: 'pci0000:00/usb1/1-2', nodes: filler, name: 'Other', serial: 'SER1' },
      { usb: 'pci0000:00/usb1/1-3', nodes: [CP_NODES_MAX], name: 'Twin', serial: 'SER2' }
    ])
    const answer = await cptAnswer(root, ['SER0'])
    expect(answer).toMatchObject({ ok: true, cameras: [{ claims: [0], sameLabel: 2 }] })
  })

  it('a whole list keeps the true count: one camera of its label is 1 (finding 5)', async () => {
    const cams: CptCam[] = Array.from({ length: CP_CAMERAS_MAX }, (_, i) => ({
      usb: `pci0000:00/usb1/1-${i + 1}`,
      nodes: [i],
      name: `Cam ${i}`,
      serial: `SER${i}`
    }))
    const answer = await cptAnswer(cptTree(cams), ['SER0'])
    expect(answer).toMatchObject({ ok: true, cameras: [{ claims: [0], sameLabel: 1 }] })
  })
})

describe('parseAsk', () => {
  const valid = Array.from({ length: CP_BINDINGS_MAX }, (_, i) => `b${i}`)

  it.each([
    ['no bindings', { bindings: [] }],
    ['32 bindings', { bindings: valid }],
    ['a fresh ask', { bindings: ['SN1'], fresh: true }]
  ])('takes %s', (_label, input) => {
    expect(parseAsk(input)).toEqual(input)
  })

  it.each([
    ['33 bindings', { bindings: [...valid, 'x'] }],
    ['a non-array', { bindings: 'SN1' }],
    ['a number', { bindings: [1] }],
    ['an empty string', { bindings: [''] }],
    ['a slash', { bindings: ['a/b'] }],
    ['a space', { bindings: ['a b'] }],
    ['a control character', { bindings: ['a\u0007b'] }],
    ['129 characters', { bindings: ['x'.repeat(129)] }],
    ['fresh false', { bindings: [], fresh: false }],
    ['fresh 1', { bindings: [], fresh: 1 }],
    ['an extra key', { bindings: [], path: '/etc/passwd' }],
    ['no bindings key', {}],
    ['null', null],
    ['an array', [['SN1']]],
    ['a string', '/etc/passwd']
  ])('refuses %s', (_label, input) => {
    expect(parseAsk(input)).toBeNull()
  })
})
