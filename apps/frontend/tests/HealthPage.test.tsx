import { afterEach, expect, test, vi } from 'vitest'
import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { HealthPage } from '../src/HealthPage'

function showPage() {
  const client = new QueryClient({ defaultOptions: { queries: { gcTime: 0 } } })
  render(<QueryClientProvider client={client}><HealthPage /></QueryClientProvider>)
}

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
})

function ready(path: string) {
  return Response.json({ status: path.endsWith('/live') ? 'alive' : 'ready' })
}

test('checks every endpoint and distinguishes pending from ready', async () => {
  const fetcher = vi.fn(async (path: string) => ready(path))
  vi.stubGlobal('fetch', fetcher)
  showPage()
  expect(screen.getByText('Checking services')).toBeTruthy()
  expect(await screen.findByText('All checks passed')).toBeTruthy()
  expect(fetcher.mock.calls.map(args => args[0])).toEqual([
    '/health/live', '/health/ready', '/health/ready/access',
  ])
  expect(screen.getAllByText('Healthy')).toHaveLength(3)
})

test('general readiness failure leaves access visible and can recover', async () => {
  const fetcher = vi.fn(async (path: string) => path === '/health/ready'
    ? Response.json({ status: 'unavailable' }, { status: 503 }) : ready(path))
  vi.stubGlobal('fetch', fetcher)
  showPage()
  expect(await screen.findByText('Service disruption')).toBeTruthy()
  expect(screen.getAllByText('Healthy')).toHaveLength(2)
  expect(screen.getByText('Unavailable')).toBeTruthy()
  fetcher.mockImplementation(async path => ready(path))
  fireEvent.click(screen.getByRole('button', { name: 'Refresh' }))
  expect(await screen.findByText('All checks passed')).toBeTruthy()
})

test('network and invalid responses cannot show a green state', async () => {
  vi.stubGlobal('fetch', vi.fn().mockRejectedValueOnce(new Error('offline'))
    .mockResolvedValueOnce(Response.json({ status: 'wrong' }))
    .mockResolvedValueOnce(new Response('not json')))
  showPage()
  expect(await screen.findByText('Gateway unreachable')).toBeTruthy()
})

test('dashboard never renders diagnostic fields, rejected errors or connection details', async () => {
  const fields = {
    host: 'audit.invalid', version: '99.88.77',
    dsn: 'postgresql://audit.invalid/db', error: 'raw-driver-error',
  }
  vi.stubGlobal('fetch', vi.fn()
    .mockResolvedValueOnce(Response.json({ status: 'alive', ...fields }))
    .mockResolvedValueOnce(Response.json({ status: 'unavailable', ...fields }, { status: 503 }))
    .mockRejectedValueOnce(new Error(Object.values(fields).join(' '))))
  showPage()
  await screen.findByText('Service disruption')
  for (const status of ['Healthy', 'Unavailable', 'Unreachable']) {
    expect(screen.getByText(status)).toBeTruthy()
  }
  for (const marker of Object.values(fields)) {
    expect(document.body.innerHTML).not.toContain(marker)
  }
})
