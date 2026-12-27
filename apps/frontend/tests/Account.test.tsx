import { render, screen, cleanup, fireEvent } from '@testing-library/react'
import { MemoryRouter } from 'react-router'
import { afterEach, expect, test, vi } from 'vitest'
import { AccessForm } from '../src/Account'
import { takeLink, auth, forget } from '../src/services/account'

afterEach(() => { cleanup(); forget(); vi.unstubAllGlobals() })

test('validates before submitting credentials', async () => {
  const send = vi.fn()
  vi.stubGlobal('fetch', send)
  render(<MemoryRouter><AccessForm mode="login" done={vi.fn()} /></MemoryRouter>)
  fireEvent.click(screen.getByRole('button', { name: 'Sign in' }))
  expect(await screen.findByText('Enter a valid email address.')).toBeTruthy()
  expect(screen.getByText('Use at least 12 characters.')).toBeTruthy()
  expect(send).not.toHaveBeenCalled()
})

test('verification requires the registration password before submitting', async () => {
  const send = vi.fn()
  vi.stubGlobal('fetch', send)
  render(<MemoryRouter><AccessForm mode="verify" done={vi.fn()} /></MemoryRouter>)
  const password = screen.getByLabelText('Password')
  expect(password.getAttribute('type')).toBe('password')
  expect(password.getAttribute('autocomplete')).toBe('current-password')
  fireEvent.click(screen.getByRole('button', { name: 'Verify email' }))
  expect(await screen.findByText('Use at least 12 characters.')).toBeTruthy()
  expect(send).not.toHaveBeenCalled()
})

test('removes fragment before any redemption request', () => {
  const token = 'x'.repeat(43)
  history.replaceState(null, '', '/#reset=' + token)
  expect(takeLink()).toEqual({ kind: 'reset', token })
  expect(location.hash).toBe('')
  expect(takeLink()).toBeNull()
})

test('uses a browser lock, custom header and no persistent access storage', async () => {
  const lock = vi.fn((_name: string, task: () => Promise<void>) => task())
  vi.stubGlobal('navigator', { locks: { request: lock } })
  const send = vi.fn().mockResolvedValue(Response.json({
    access_token: 'synthetic-marker', user: { id: '1' },
  }))
  vi.stubGlobal('fetch', send)
  await auth('login', {})
  expect(lock).toHaveBeenCalledOnce()
  expect(send.mock.calls[0]?.[1].headers['X-Nexus-CSRF']).toBe('1')
  expect(localStorage.length + sessionStorage.length).toBe(0)
})
