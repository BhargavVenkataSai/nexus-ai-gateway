import { useQuery } from '@tanstack/react-query'
import { Activity, CircleCheck, CircleDashed, CircleAlert, RefreshCw } from 'lucide-react'
import { Button } from './components/ui/button'
import { check, probes, type Result } from './services/health'

function SignalMap({ results }: { results?: Result[] }) {
  return (
    <svg className="map" viewBox="0 0 228 100" fill="none" aria-hidden="true">
      <defs>
        <pattern id="grid" width="10" height="10" patternUnits="userSpaceOnUse">
          <circle cx="5" cy="5" r=".8" fill="currentColor" opacity=".25" />
        </pattern>
      </defs>
      <rect width="228" height="100" fill="url(#grid)" />
      {probes.map((probe, i) => {
        const y = 16 + i * 34
        const result = results?.[i]
        return <g key={probe.path} className={result ? result.toLowerCase() : ''}>
          <path d={`M 50 50 H 82 C 114 50 106 ${y} 140 ${y} H 184`}
            stroke="currentColor" strokeWidth="1.5" />
          <circle cx="184" cy={y} r="8" fill="var(--panel)" stroke="currentColor" />
          <circle cx="184" cy={y} r="4" fill="currentColor" />
        </g>
      })}
      <rect x="28" y="29" width="42" height="42" rx="11" fill="var(--panel)" stroke="currentColor" />
      <path d="M37 51h6l4-10 5 18 4-8h6" stroke="currentColor" strokeWidth="2" strokeLinejoin="round" />
    </svg>
  )
}

export function HealthPage() {
  const { data, dataUpdatedAt, isFetching, refetch } = useQuery({
    queryKey: ['health'],
    queryFn: ({ signal }) => Promise.all(probes.map(probe => check(probe, signal))),
    refetchInterval: 30000,
    retry: false,
  })
  const healthy = data?.filter(value => value === 'Healthy').length
  const status = !data ? 'Checking services' : healthy === probes.length ? 'All checks passed'
    : data.every(value => value === 'Unreachable') ? 'Gateway unreachable' : 'Service disruption'
  const ok = healthy === probes.length
  return (
    <>
      <header>
        <div className="wrap flex items-center gap-3">
          <svg width="32" height="32" viewBox="0 0 32 32" aria-hidden="true">
            <rect width="32" height="32" rx="9" fill="var(--brand)" />
            <path d="M8 24V8l16 16V8M8 16l8 8M16 8l8 8" stroke="white" strokeWidth="2.4" fill="none" />
          </svg>
          <span className="brand">Nexus</span><span className="product">AI Gateway</span>
          <a className="ml-auto" href="/">Account</a>
        </div>
      </header>
      <main className="wrap">
        <div className="heading flex items-center justify-between gap-3">
          <h1>Gateway health</h1>
          <Button disabled={isFetching} onClick={() => void refetch()}>
            <RefreshCw size={16} aria-hidden className={isFetching ? 'motion-safe:animate-spin' : ''} />
            {isFetching ? 'Checking' : 'Refresh'}
          </Button>
        </div>
        <section className={`summary ${!data ? 'pending' : ok ? 'good' : 'warn'}`} role="status">
          <div>
            <h2><span className="beacon" />{status}</h2>
            <p>{!data ? 'Waiting for the gateway…' : `${healthy} of ${probes.length} checks healthy`}</p>
          </div>
          <SignalMap results={data} />
        </section>
        <section aria-labelledby="checks">
          <h2 className="caption" id="checks"><Activity size={17} aria-hidden /> Service checks</h2>
          <ul className="checks">
            {probes.map((probe, i) => {
              const state = data?.[i]
              const Icon = !state ? CircleDashed : state === 'Healthy' ? CircleCheck : CircleAlert
              return <li key={probe.path}>
                <div><h3>{probe.label}</h3><p>{probe.detail}</p></div>
                <code>{probe.path}</code>
                <span className={`badge ${state?.toLowerCase() ?? 'pending'}`}>
                  <Icon size={16} aria-hidden />{state ?? 'Checking'}
                </span>
              </li>
            })}
          </ul>
        </section>
        <footer>
          <span>Checks every 30 seconds</span>
          <span>{dataUpdatedAt > 0 && `Last checked ${new Date(dataUpdatedAt).toLocaleTimeString()}`}</span>
        </footer>
      </main>
    </>
  )
}
