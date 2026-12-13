import React, { useEffect, useState } from 'react'
import { Link, useNavigate, useSearchParams } from 'react-router'

import Toast from '../components/Toast'
import { inspectInvitation, registerWithInvitation } from '../services/api'
import { useAuth } from '../services/auth'
import type { UserInvitationPublic } from '../services/types'
import { passwordPolicyMessage } from '../utils/password'
import { errorMessage } from '../utils/ui'

function readInvitationToken(value: string): string {
  const input = value.trim()
  if (!input) return ''
  try {
    return new URL(input).searchParams.get('token') ?? ''
  } catch {
    return input.startsWith('thi_') ? input : ''
  }
}

export default function Register() {
  const auth = useAuth()
  const navigate = useNavigate()
  const [searchParams, setSearchParams] = useSearchParams()
  const token = searchParams.get('token') ?? ''
  const [invitationLink, setInvitationLink] = useState('')
  const [invitation, setInvitation] = useState<UserInvitationPublic | null>(null)
  const [loading, setLoading] = useState(Boolean(token))
  const [submitting, setSubmitting] = useState(false)
  const [username, setUsername] = useState('')
  const [password, setPassword] = useState('')
  const [passwordConfirmation, setPasswordConfirmation] = useState('')
  const [message, setMessage] = useState<string | null>(null)
  const [accountCreated, setAccountCreated] = useState(false)

  useEffect(() => {
    if (!token) {
      setLoading(false)
      return
    }
    let cancelled = false
    setInvitation(null)
    setLoading(true)
    setMessage(null)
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

  function continueWithInvitation(event: React.FormEvent): void {
    event.preventDefault()
    const nextToken = readInvitationToken(invitationLink)
    if (!nextToken) {
      setMessage('Paste the complete invitation URL supplied by your administrator.')
      return
    }
    setSearchParams({ token: nextToken })
  }

  async function submit(event: React.FormEvent): Promise<void> {
    event.preventDefault()
    const policyMessage = passwordPolicyMessage(password)
    if (policyMessage) {
      setMessage(policyMessage)
      return
    }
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
      {!invitation && !loading && !accountCreated && (
        <form onSubmit={continueWithInvitation} className="grid" aria-label="invitation link form">
          <label>
            <span className="muted">Invitation URL</span>
            <input
              className="input"
              value={invitationLink}
              onChange={(event) => setInvitationLink(event.target.value)}
              placeholder="Paste the complete URL sent by your administrator"
              autoComplete="url"
              required
            />
          </label>
          <button className="button" type="submit">Continue</button>
        </form>
      )}
      {loading && <div className="feedback info">Checking invitation…</div>}
      {message && (
        <Toast
          kind={accountCreated ? 'info' : 'error'}
          text={message}
          onDismiss={() => setMessage(null)}
        />
      )}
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
              <input className="input" type="password" aria-label="Password (min. 8 characters)"
                value={password} onChange={(event) => setPassword(event.target.value)}
                required minLength={8} maxLength={256} autoComplete="new-password" />
              <span className="muted small">At least 8 characters, uppercase, number and special character.</span>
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
