import { useSyncExternalStore } from 'react'
import { QueryClient } from '@tanstack/react-query'

export const queries = new QueryClient({ defaultOptions: { queries: { retry: false } } })
export type User = { id: string, email: string, name: string }
type Grant = { user: User, access_token: string }
let grant: Grant | null | undefined
const listeners = new Set<() => void>()

export function useAccount() {
  return useSyncExternalStore(fn => {
    listeners.add(fn)
    return () => { listeners.delete(fn) }
  }, () => grant ? grant.user : grant)
}

export function forget() {
  grant = null
  queries.clear()
  listeners.forEach(fn => fn())
}

export function takeLink() {
  const fragment = window.location.hash
  if (!fragment) return null
  history.replaceState(null, '', location.pathname)
  const match = /^#(verify|reset|invite)=([\w-]{43})$/.exec(fragment)
  return match ? { kind: match[1]!, token: match[2]! } : null
}

export class Failure extends Error {
  constructor(public status: number) {
    super(({
      400: 'This link is invalid or expired. Request another link.',
      401: 'Check your email and password and verify your address before signing in.',
      403: 'This action is unavailable for your account or browser origin.',
      404: 'This item is unavailable. Check the account and link.',
      409: 'That name or membership is already in use.',
      422: 'Check the form fields and try again.',
      429: 'Too many attempts. Wait a minute and try again.',
    } as Record<number, string>)[status] ?? 'Service unavailable. Please try again.')
  }
}

async function send<T>(path: string, method: string, body?: unknown, access?: string): Promise<T> {
  const response = await fetch('/api/v1/' + path, {
    method, credentials: 'same-origin', cache: 'no-store',
    headers: {
      'Content-Type': 'application/json', 'X-Nexus-CSRF': '1',
      ...(access ? { Authorization: 'Bearer ' + access } : {}),
    },
    body: body === undefined ? undefined : JSON.stringify(body),
  })
  if (!response.ok) throw new Failure(response.status)
  return response.status === 204 ? undefined as T : response.json()
}

// Serialize rotation across tabs. Concurrent requests within a tab reuse the winner.
async function exclusive(work: () => Promise<void>): Promise<void> {
  await navigator.locks.request('nexus-refresh', work)
}

export function message(error: unknown) {
  return error instanceof Failure ? error.message : 'Connection failed. Please try again.'
}

function signedIn(next: Grant) {
  if (grant?.user.id !== next.user.id) queries.clear()
  grant = next
  listeners.forEach(fn => fn())
}

async function renew(expected?: Grant) {
  return exclusive(async () => {
    if (expected !== grant) return
    try {
      const next = await send<Grant>('auth/refresh', 'POST', {})
      if (expected && next.user.id !== expected.user.id) {
        forget()
        throw new Failure(401)
      }
      signedIn(next)
    } catch (error) {
      if (error instanceof Failure && error.status === 401) forget()
      throw error
    }
  })
}

export async function restore() {
  try { await renew() }
  catch (error) {
    forget()
    if (!(error instanceof Failure && error.status === 401)) throw error
  }
}

export async function auth(action: string, data: object) {
  return exclusive(async () => {
    const result = await send<Grant>('auth/' + action, 'POST', data)
    if (action === 'login') signedIn(result)
    if (action === 'logout' || action === 'password/reset') forget()
  })
}

export async function api<T>(path: string, method = 'GET', body?: unknown): Promise<T> {
  const previous = grant
  if (!previous) throw new Failure(401)
  try { return await send<T>(path, method, body, previous.access_token) }
  catch (error) {
    if (!(error instanceof Failure && error.status === 401)) throw error
    await renew(previous)
    if (!grant || grant.user.id !== previous.user.id) throw new Failure(401)
    return send<T>(path, method, body, grant.access_token)
  }
}
