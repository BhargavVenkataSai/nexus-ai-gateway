import { useState } from 'react'
import { Link, useNavigate, useLocation } from 'react-router'
import { useForm } from 'react-hook-form'
import { zodResolver } from '@hookform/resolvers/zod'
import { z } from 'zod'
import { Activity, ArrowRight, MailCheck } from 'lucide-react'
import { Button } from './components/ui/button'
import { api, auth, Failure, message, takeLink, useAccount } from './services/account'
import { Workspace } from './Workspace'

const link = takeLink()
const screens = {
  login: ['Sign in', 'Sign in'],
  register: ['Create your account', 'Create account'],
  forgot: ['Recover your account', 'Send reset link'],
  reset: ['Choose a new password', 'Reset password'],
  verify: ['Verify your email', 'Verify email'],
  invite: ['Join organization', 'Accept invitation'],
}
type Mode = keyof typeof screens

export function AccessForm({ mode, done }: { mode: Mode, done: (notice: string) => void }) {
  const [error, setError] = useState('')
  const email = ['register','login','forgot'].includes(mode)
  const password = ['register','login','verify','reset'].includes(mode)
  const existingPassword = mode === 'login' || mode === 'verify'
  const schema = z.object({
    name: mode === 'register' ? z.string().trim().min(1, 'Enter your name.').max(80) : z.never().optional(),
    email: email ? z.email('Enter a valid email address.') : z.never().optional(),
    password: password ? z.string().min(12, 'Use at least 12 characters.').max(128) : z.never().optional(),
  })
  const { register, handleSubmit, formState: { errors, isSubmitting } } = useForm({
    resolver: zodResolver(schema),
  })
  const [title, action] = screens[mode]
  const submit = handleSubmit(async data => {
    setError('')
    try {
      if (mode === 'invite') {
        await api('invitations/accept', 'POST', { token: link?.token })
      } else if (mode === 'verify' || mode === 'reset') {
        await auth(mode === 'verify' ? 'verify' : 'password/reset', { ...data, token: link?.token })
      } else {
        await auth(mode === 'forgot' ? 'password/forgot' : mode, data)
      }
      done({
        register: 'Check the local inbox for your verification link.',
        forgot: 'If the address is registered, a reset link is in the local inbox.',
        reset: 'Password changed. Sign in with your new password.',
        verify: 'Address verified. You can now sign in.',
        login: '', invite: 'Invitation accepted.',
      }[mode])
    } catch (err) {
      setError(mode === 'verify' && err instanceof Failure && err.status === 400
        ? 'Check the password and link from the same registration. If the link expired, register again.'
        : message(err))
    }
  })
  return <section className="card access">
    <h1>{title}</h1>
    {mode === 'verify' && <p>Enter the password you chose when you registered.
      If you didn’t request this link, close this page.</p>}
    <form onSubmit={submit} noValidate>
      {mode === 'register' && <label>Name
        <input autoComplete="name" {...register('name')} />
        {errors.name && <small role="alert">{errors.name.message}</small>}
      </label>}
      {email && <label>Email
        <input type="email" autoComplete="email" {...register('email')} />
        {errors.email && <small role="alert">{errors.email.message}</small>}
      </label>}
      {password && <label>Password
        <input type="password" autoComplete={existingPassword ? 'current-password' : 'new-password'}
          {...register('password')} />
        {errors.password ? <small role="alert">{errors.password.message}</small> :
          !existingPassword && <small>Use 12–128 characters.</small>}
      </label>}
      {mode === 'login' && <Link to="/forgot">Forgot password?</Link>}
      {error && <p role="alert">{error}</p>}
      <Button type="submit" className="primary" disabled={isSubmitting}>
        {isSubmitting ? 'Working…' : action} <ArrowRight size={16} />
      </Button>
    </form>
    {mode === 'login' ? <p>New to Nexus? <Link to="/register">Create account</Link></p> :
      <Link to="/" onClick={() => { if (link) location.assign('/') }}>Back to sign in</Link>}
  </section>
}

export function Account({ unavailable }: { unavailable: boolean }) {
  const user = useAccount()
  const navigate = useNavigate()
  const { pathname } = useLocation()
  const [pending, setPending] = useState(link?.kind)
  const [notice, setNotice] = useState(unavailable ? 'Session restore failed. Try signing in again.' : '')
  const view = pathname === '/register' ? 'register' : pathname === '/forgot' ? 'forgot' : 'login'
  const mode = pending === 'reset' || pending === 'verify' ? pending :
    pending === 'invite' && user ? 'invite' : view
  function done(text: string) {
    if (pending === mode) setPending(undefined)
    setNotice(text)
    navigate('/', { replace: true })
  }
  return <>
    <header><div className="wrap flex items-center gap-3">
      <span className="brand-mark">N</span><span className="brand">Nexus</span>
      <span className="product">AI Gateway</span>
      <Link to="/status" className="ml-auto flex items-center gap-2"><Activity size={16} />Health</Link>
    </div></header>
    <main className="wrap identity">
      {notice && <p className="notice" role="status"><MailCheck size={18} />{notice}</p>}
      {pending === 'invite' && !user && <p className="notice">Sign in with the invited address to continue.</p>}
      {user && !pending ? <Workspace user={user} /> :
        <AccessForm key={mode} mode={mode} done={done} />}
    </main>
  </>
}
