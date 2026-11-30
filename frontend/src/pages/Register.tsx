import React, { useEffect, useState } from 'react'
import { Link, useNavigate, useSearchParams } from 'react-router'

import { inspectInvitation, registerWithInvitation } from '../services/api'
import { useAuth } from '../services/auth'
import type { UserInvitationPublic } from '../services/types'
import { errorMessage } from '../utils/ui'

export default function Register() {
  const auth = useAuth()
  const navigate = useNavigate()
  const [searchParams] = useSearchParams()
  const token = searchParams.get('token') ?? ''
  const [invitation, setInvitation] = useState<UserInvitationPublic | null>(null)
  const [loading, setLoading] = useState(Boolean(token))
  const [submitting, setSubmitting] = useState(false)
  const [username, setUsername] = useState('')
  const [password, setPassword] = useState('')
  const [passwordConfirmation, setPasswordConfirmation] = useState('')
  const [message, setMessage] = useState<string | null>(
    token ? null : 'This registration link does not include an invitation token.',
  )
  const [accountCreated, setAccountCreated] = useState(false)

  useEffect(() => {
    if (!token) return
    let cancelled = false
    inspectInvitation(token)
      .then((result) => {
        if (!cancelled) setInvitation(result)
      })
      .catch((error: unknown) => {
        if (!cancelled) setMessage(errorMessage(error))
      })
      .finally(() => {
        if (!cancelled) setLoading(false)
      })
    return () => {
      cancelled = true
    }
  }, [token])

  async function submit(event: React.FormEvent): Promise<void> {
    event.preventDefault()
    if (password !== passwordConfirmation) {
      setMessage('Passwords do not match.')
      return
    }
    setSubmitting(true)
    setMessage(null)
    try {
      await registerWithInvitation({ token, username: username.trim(), password })
      setAccountCreated(true)
      try {
        await auth.login(username.trim(), password)
        navigate('/', { replace: true })
      } catch (error) {
        setMessage(`Account created. Automatic sign-in failed: ${errorMessage(error)}`)
      }
    } catch (error) {
      setMessage(errorMessage(error))
    } finally {
      setSubmitting(false)
    }
  }

  return (
    <div className="card" style={{ maxWidth: 560, margin: '0 auto' }}>
      <h2 className="page-title">Create your TargetHub account</h2>
      <p className="muted">Registration is invitation-only. The role and profile below are set by your administrator.</p>
      {loading && <div className="feedback info">Checking invitation…</div>}
      {message && <div className={`feedback ${accountCreated ? 'info' : 'error'}`} role="alert">{message}</div>}
      {invitation && !accountCreated && (
        <>
          <dl className="definition-list">
            <dt>Email</dt><dd>{invitation.email}</dd>
            <dt>Display name</dt><dd>{invitation.display_name || 'Not set'}</dd>
            <dt>Role</dt><dd>{invitation.role}</dd>
            <dt>Expires</dt><dd>{new Date(invitation.expires_at).toLocaleString()}</dd>
          </dl>
          <form onSubmit={(event) => void submit(event)} className="grid">
            <label>
              <span className="muted">Username</span>
              <input className="input" value={username} onChange={(event) => setUsername(event.target.value)}
                required minLength={3} maxLength={100} autoComplete="username" />
            </label>
            <label>
              <span className="muted">Password (min. 8 characters)</span>
              <input className="input" type="password" value={password} onChange={(event) => setPassword(event.target.value)}
                required minLength={8} maxLength={256} autoComplete="new-password" />
            </label>
            <label>
              <span className="muted">Confirm password</span>
              <input className="input" type="password" value={passwordConfirmation}
                onChange={(event) => setPasswordConfirmation(event.target.value)}
                required minLength={8} maxLength={256} autoComplete="new-password" />
            </label>
            <button className="button" type="submit" disabled={submitting}>
              {submitting ? 'Creating account…' : 'Create account'}
            </button>
          </form>
        </>
      )}
      {!invitation && !loading && <p><Link to="/login">Return to sign in</Link></p>}
      {accountCreated && <p><Link to="/login">Continue to sign in</Link></p>}
    </div>
  )
}
