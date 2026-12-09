// SOLUSDEV-331 T7 (ADR-041 amendment 2026-12-06): Onshape in Firefox is a
// site-bound window. Main trusts only the literal host cad.onshape.com.
import { describe, expect, it } from 'vitest'
import { frontFromIdentify, isSolFrontApp, ONSHAPE_SITE } from './frontAppShape'

const SITE_FRONT = {
  drivable: true,
  binding: 'site',
  site: 'cad.onshape.com',
  bundleId: 'org.mozilla.firefox',
  name: 'Firefox',
  pid: 4242,
  windowId: 77,
  title: 'Part Studio 1 | Onshape',
  bounds: { x: 0, y: 0, width: 800, height: 600 }
}
const DENIED = {
  drivable: false,
  binding: null,
  bundleId: 'org.mozilla.firefox',
  name: 'Firefox'
}

describe('frontFromIdentify — site-bound', () => {
  it('keeps site and the window fields, nothing else', () => {
    expect(frontFromIdentify(SITE_FRONT)).toEqual({
      drivable: true,
      binding: 'site',
      site: ONSHAPE_SITE,
      bundleId: 'org.mozilla.firefox',
      name: 'Firefox',
      pid: 4242,
      windowId: 77,
      title: 'Part Studio 1 | Onshape'
    })
  })

  it.each([
    ['another host', { ...SITE_FRONT, site: 'evil.example.com' }],
    ['a look-alike host', { ...SITE_FRONT, site: 'cad.onshape.com.evil.io' }],
    ['upper case', { ...SITE_FRONT, site: 'CAD.onshape.com' }],
    ['a url', { ...SITE_FRONT, site: 'https://cad.onshape.com' }],
    ['a missing site', { ...SITE_FRONT, site: undefined }],
    ['a non-string site', { ...SITE_FRONT, site: 5 }],
    ['an oversize site', { ...SITE_FRONT, site: 'a'.repeat(5000) }],
    ['no window', { ...SITE_FRONT, windowId: 0 }],
    ['a non-Firefox bundle', { ...SITE_FRONT, bundleId: 'com.google.Chrome' }]
  ])('%s is not drivable, with no pid, title or site', (_label, front) => {
    expect(frontFromIdentify(front)).toEqual({
      drivable: false,
      binding: null,
      bundleId: front.bundleId,
      name: 'Firefox'
    })
  })

  it('a wrong_site Firefox is not drivable (binding site collapses to null)', () => {
    const reply = { ...DENIED, binding: 'site', reason: 'wrong_site' }
    expect(frontFromIdentify(reply)).toEqual(DENIED)
  })

  it('a site on a window-bound front is dropped', () => {
    const out = frontFromIdentify({
      ...SITE_FRONT,
      binding: 'window',
      bundleId: 'org.freecad.FreeCAD'
    })
    expect(out).not.toHaveProperty('site')
  })
})

describe('isSolFrontApp — site-bound', () => {
  const ok = frontFromIdentify(SITE_FRONT)

  it('accepts what main produces', () => {
    expect(isSolFrontApp(ok)).toBe(true)
  })

  it.each([
    ['another site', { ...ok, site: 'example.com' }],
    ['no site', { ...ok, site: undefined }],
    ['no window', { ...ok, windowId: null }],
    ['a site on a window-bound front', { ...ok, binding: 'window' }]
  ])('rejects %s', (_label, raw) => {
    expect(isSolFrontApp(raw)).toBe(false)
  })
})
