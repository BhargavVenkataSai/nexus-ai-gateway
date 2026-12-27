import { useState } from 'react'
import { useInfiniteQuery, useMutation } from '@tanstack/react-query'
import { Boxes, Monitor, LogOut, Plus, Building2 } from 'lucide-react'
import { api, auth, forget, message, queries, type User } from './services/account'
import { Button } from './components/ui/button'

type Entry = { id: string, name: string, slug: string, role?: string }
type Session = { id: string, is_current: boolean, created_at: string, expires_at: string }
type Page<T> = { items: T[], next_cursor: string | null }

function listKey(path: string) { return ['account', path] }

function useList<T>(path: string) {
  const result = useInfiniteQuery({
    queryKey: listKey(path),
    initialPageParam: '',
    queryFn: ({ pageParam }) => api<Page<T>>(path + (pageParam ? '?cursor=' + pageParam : '')),
    getNextPageParam: page => page.next_cursor,
  })
  const items = result.data?.pages.flatMap(page => page.items) ?? []
  const status = result.isPending ? <p role="status">Loading…</p> : result.error ?
    <p role="alert">{message(result.error)} <Button onClick={() => void result.refetch()}>Retry</Button></p> :
    result.hasNextPage ? <Button disabled={result.isFetching} onClick={() => void result.fetchNextPage()}>
      Load more
    </Button> : null
  return { items, status }
}

function Create({ path, label, select }: { path: string, label: string, select?: (id: string) => void }) {
  const create = useMutation({
    mutationFn: (body: object) => api<Entry>(path, 'POST', body),
    onSuccess: async entry => {
      await queries.invalidateQueries({ queryKey: listKey(path) })
      select?.(entry.id)
    },
  })
  return <details>
    <summary><Plus size={16} /> New {label}</summary>
    <form onSubmit={event => {
      event.preventDefault()
      const form = event.currentTarget
      create.mutate(Object.fromEntries(new FormData(form)), {
        onSuccess: () => { form.reset(); form.closest('details')?.removeAttribute('open') },
      })
    }}>
      <label>{label} name<input name="name" required maxLength={80} /></label>
      <label>Slug<input name="slug" required minLength={2} maxLength={63}
        pattern="[a-z0-9]+(-[a-z0-9]+)*" placeholder="my-team" />
        <small>Use lowercase letters, digits and single hyphens.</small></label>
      {create.error && <p role="alert">{message(create.error)}</p>}
      <Button type="submit" className="primary" disabled={create.isPending}>Create {label}</Button>
    </form>
  </details>
}

function Projects({ org }: { org: Entry }) {
  const path = 'organizations/' + org.id + '/projects'
  const { status, items } = useList<Entry>(path)
  return <>
    <h3><Boxes size={18} /> Projects in {org.name}</h3>
    {items.map(item => <div key={item.id} className="row">{item.name}<small>{item.slug}</small></div>)}
    {status ?? (!items.length && <p>No projects yet.</p>)}
    {['owner','administrator'].includes(org.role ?? '') && <Create label="project" path={path} />}
  </>
}

function Organizations() {
  const [active, setActive] = useState('')
  const { items, status } = useList<Entry>('organizations')
  const org = items.find(item => item.id === active) ?? items[0]
  return <section className="card">
    <h2><Building2 size={19} /> Organizations</h2>
    {org && <label>Current organization
      <select value={org.id} onChange={e => {
        queries.removeQueries({ predicate: q => String(q.queryKey[1]).startsWith('organizations/') })
        setActive(e.target.value)
      }}>
        {items.map(item => <option key={item.id} value={item.id}>{item.name} · {item.role}</option>)}
      </select>
    </label>}
    {status ?? (!org && <p>Create your first organization or open an invitation link.</p>)}
    <Create path="organizations" label="organization" select={setActive} />
    {org && <Projects key={org.id} org={org} />}
  </section>
}

function Sessions() {
  const path = 'me/sessions'
  const { items, status } = useList<Session>(path)
  const revoke = useMutation({
    mutationFn: (session: Session) => api(path + '/' + session.id, 'DELETE'),
    onSuccess: (_, session) => session.is_current ? forget() :
      queries.invalidateQueries({ queryKey: listKey(path) }),
  })
  return <section className="card">
    <h2><Monitor size={19} /> Active sessions</h2>
    {items.map(session => <div key={session.id} className="row">
      <div>
        <strong>{session.is_current ? 'Current session' : 'Other session'}</strong>
        <small>Started {new Date(session.created_at).toLocaleString()}</small>
        <small>Expires {new Date(session.expires_at).toLocaleDateString()}</small>
      </div>
      <Button disabled={revoke.isPending} onClick={() => {
        if (window.confirm('End this session immediately?')) revoke.mutate(session)
      }}>Revoke</Button>
    </div>)}
    {status}
    {revoke.error && <p role="alert">{message(revoke.error)}</p>}
  </section>
}

export function Workspace({ user }: { user: User }) {
  const logout = useMutation({ mutationFn: () => auth('logout', {}) })
  return <>
    <div className="row">
      <div><h1>{user.name}</h1><p>{user.email}</p></div>
      <Button disabled={logout.isPending} onClick={() => logout.mutate()}>
        <LogOut size={16} />Sign out
      </Button>
    </div>
    {logout.error && <p role="alert">Sign out could not be confirmed. Revoke this session below.</p>}
    <div className="account-grid"><Organizations /><Sessions /></div>
  </>
}
