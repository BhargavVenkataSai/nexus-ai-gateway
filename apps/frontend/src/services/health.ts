export const probes = [
  { label: 'API process', path: '/health/live', expected: 'alive',
    detail: 'Can the API respond to requests?' },
  { label: 'Gateway readiness', path: '/health/ready', expected: 'ready',
    detail: 'Checks the database schema and Redis connection.' },
  { label: 'Access readiness', path: '/health/ready/access', expected: 'ready',
    detail: 'Checks the database schema independently of Redis.' },
] as const

type Probe = (typeof probes)[number]
export type Result = 'Healthy' | 'Unavailable' | 'Unreachable'

export async function check(probe: Probe, signal: AbortSignal): Promise<Result> {
  try {
    const response = await fetch(probe.path, {
      signal: AbortSignal.any([signal, AbortSignal.timeout(5000)]),
      cache: 'no-store',
    })
    const data: unknown = await response.json()
    if (data && typeof data === 'object' && 'status' in data) {
      if (response.status === 200 && data.status === probe.expected) return 'Healthy'
      if (response.status === 503 && data.status === 'unavailable') return 'Unavailable'
    }
  } catch (error) {
    if (signal.aborted) throw error
  }
  return 'Unreachable'
}
