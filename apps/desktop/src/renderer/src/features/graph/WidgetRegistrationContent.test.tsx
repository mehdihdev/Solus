import { fireEvent, render, screen } from '@testing-library/react'
import { expect, it, vi } from 'vitest'
import type { Entity } from '../../lib/api/resources'
import { WidgetRegistrationContent } from './WidgetRegistrationContent'
const widget: Entity = {
  id: 'widget',
  name: 'Parts list',
  type: 'solus:widget',
  domain: 'workspace',
  origin: 'system',
  project_id: 'p1',
  source_key: null,
  properties: {
    slug: 'parts-list',
    enabled: true,
    blocked: false,
    version: '1.2',
    publisher: 'Team',
    views: ['page']
  }
}
it('shows registered metadata and opens its supported page', () => {
  const open = vi.fn()
  render(
    <WidgetRegistrationContent entity={widget} projectId="p1" mode="Guide" onOpenWidget={open} />
  )
  expect(screen.getByText(/1.2/)).toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: 'Open Parts list' }))
  expect(open).toHaveBeenCalledWith('parts-list')
})
it.each([
  { enabled: false, blocked: false },
  { enabled: true, blocked: true },
  { enabled: true, blocked: false, views: ['widget'] }
])('does not open disabled, blocked or page-less widgets: %j', (properties) => {
  const open = vi.fn()
  render(
    <WidgetRegistrationContent
      entity={{ ...widget, properties: { ...widget.properties, ...properties } }}
      projectId="p1"
      mode="Expert"
      onOpenWidget={open}
    />
  )
  expect(screen.queryByRole('button')).not.toBeInTheDocument()
  expect(open).not.toHaveBeenCalled()
})
it('opens the persisted Live Bench through its existing callback', () => {
  const open = vi.fn()
  render(
    <WidgetRegistrationContent
      entity={{ ...widget, type: 'solus:live_bench', name: 'Live Bench' }}
      projectId="p1"
      mode="Guide"
      onOpenBench={open}
    />
  )
  fireEvent.click(screen.getByRole('button', { name: 'Open Live Bench' }))
  expect(open).toHaveBeenCalledOnce()
})
it('offers Open widgets under Open Live Bench only when the widgets view can open (SOLUSDEV-330)', () => {
  const bench: Entity = { ...widget, type: 'solus:live_bench', name: 'Live Bench' }
  const openWidgets = vi.fn()
  const view = render(
    <WidgetRegistrationContent
      entity={bench}
      projectId="p1"
      mode="Expert"
      onOpenBench={vi.fn()}
      onOpenWidgets={openWidgets}
    />
  )
  const names = screen.getAllByRole('button').map((b) => b.textContent)
  expect(names).toEqual(['Open Live Bench', 'Open widgets'])
  fireEvent.click(screen.getByRole('button', { name: 'Open widgets' }))
  expect(openWidgets).toHaveBeenCalledOnce()
  view.rerender(
    <WidgetRegistrationContent entity={bench} projectId="p1" mode="Expert" onOpenBench={vi.fn()} />
  )
  expect(screen.queryByRole('button', { name: 'Open widgets' })).toBeNull()
})
it('never offers Open widgets on an installed widget card', () => {
  render(
    <WidgetRegistrationContent
      entity={widget}
      projectId="p1"
      mode="Guide"
      onOpenWidget={vi.fn()}
      onOpenWidgets={vi.fn()}
    />
  )
  expect(screen.getAllByRole('button').map((b) => b.textContent)).toEqual(['Open Parts list'])
})
it('refuses foreign and connector-authored lookalikes', () => {
  const view = render(
    <WidgetRegistrationContent
      entity={{ ...widget, project_id: 'p2' }}
      projectId="p1"
      mode="Guide"
    />
  )
  expect(view.container).toBeEmptyDOMElement()
  view.rerender(
    <WidgetRegistrationContent
      entity={{ ...widget, origin: 'connector' }}
      projectId="p1"
      mode="Guide"
    />
  )
  expect(view.container).toBeEmptyDOMElement()
})
