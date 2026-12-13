import React, { useCallback, useEffect, useState } from 'react'
import { useNavigate } from 'react-router'

import Toast from '../../components/Toast'
import {
  createUser,
  createUserInvitation,
  deleteUser,
  listUserInvitations,
  listUsers,
  revokeUserInvitation,
  updateUser,
} from '../../services/api'
import { useAuth } from '../../services/auth'
import { ROLES, type UserAdmin, type UserInvitation, type UserInvitationCreated, type UserRole } from '../../services/types'
import { passwordPolicyMessage } from '../../utils/password'
import { errorMessage, relativeTime } from '../../utils/ui'

const REFRESH_INTERVAL_MS = 15_000

const ROLE_HELP: Record<UserRole, string> = {
  admin: 'manages targets, agents, users and settings',
  user: 'reserves targets and operates hardware',
  viewer: 'read-only: sees targets and the calendar',
}

function primaryRole(user: UserAdmin): UserRole {
  if (user.roles.includes('admin')) return 'admin'
  if (user.roles.includes('user')) return 'user'
  return 'viewer'
}

async function copyText(text: string): Promise<void> {
  if (navigator.clipboard?.writeText) {
    try {
      await navigator.clipboard.writeText(text)
      return
    } catch {
      // Plain HTTP or browser policy may deny the Clipboard API; use the legacy fallback below.
    }
  }

  const textarea = document.createElement('textarea')
  textarea.value = text
  textarea.setAttribute('readonly', '')
  textarea.style.position = 'fixed'
  textarea.style.opacity = '0'
  document.body.append(textarea)
  textarea.select()
  textarea.setSelectionRange(0, text.length)
  const copied = document.execCommand('copy')
  textarea.remove()
  if (!copied) throw new Error('copy command was rejected')
}

export default function AdminUsers() {
  const auth = useAuth()
  const navigate = useNavigate()
  const [users, setUsers] = useState<UserAdmin[]>([])
  const [invitations, setInvitations] = useState<UserInvitation[]>([])
  const [loading, setLoading] = useState(true)
  const [busy, setBusy] = useState(false)
  const [message, setMessage] = useState<{ kind: 'error' | 'info'; text: string } | null>(null)
  const [draft, setDraft] = useState({ username: '', display_name: '', email: '', password: '', role: 'user' as UserRole })
  const [inviteDraft, setInviteDraft] = useState({
    email: '',
    display_name: '',
    role: 'user' as UserRole,
    expires_hours: 72,
  })
  const [createdInvite, setCreatedInvite] = useState<UserInvitationCreated | null>(null)
  const [resets, setResets] = useState<Record<number, string>>({})
  const directPasswordError = passwordPolicyMessage(draft.password)
  const dismissToast = useCallback(() => setMessage(null), [])

  async function load(showLoading = false): Promise<void> {
    if (showLoading) setLoading(true)
    try {
      const [userList, invitationList] = await Promise.all([listUsers(), listUserInvitations()])
      setUsers(userList)
      setInvitations(invitationList)
    } catch (error) {
      setMessage({ kind: 'error', text: errorMessage(error) })
    } finally {
      setLoading(false)
    }
  }

  useEffect(() => {
    void load(true)
    const timer = window.setInterval(() => {
      if (document.visibilityState === 'visible') void load()
    }, REFRESH_INTERVAL_MS)
    const refreshOnFocus = () => {
      if (document.visibilityState === 'visible') void load()
    }
    window.addEventListener('focus', refreshOnFocus)
    document.addEventListener('visibilitychange', refreshOnFocus)
    return () => {
      window.clearInterval(timer)
      window.removeEventListener('focus', refreshOnFocus)
      document.removeEventListener('visibilitychange', refreshOnFocus)
    }
  }, [])

  async function act(work: () => Promise<unknown>, success: string): Promise<boolean> {
    setBusy(true)
    setMessage(null)
    try {
      await work()
      setMessage({ kind: 'info', text: success })
      await load()
      return true
    } catch (error) {
      setMessage({ kind: 'error', text: errorMessage(error) })
      return false
    } finally {
      setBusy(false)
    }
  }

  async function create(event: React.FormEvent): Promise<void> {
    event.preventDefault()
    await act(
      () =>
        createUser({
          username: draft.username.trim(),
          password: draft.password,
          roles: [draft.role],
          display_name: draft.display_name.trim() || null,
          email: draft.email.trim() || null,
        }),
      `User ${draft.username.trim()} created.`,
    )
    setDraft({ username: '', display_name: '', email: '', password: '', role: 'user' })
  }

  async function invite(event: React.FormEvent): Promise<void> {
    event.preventDefault()
    setBusy(true)
    setMessage(null)
    try {
      const result = await createUserInvitation({
        email: inviteDraft.email.trim(),
        display_name: inviteDraft.display_name.trim() || null,
        role: inviteDraft.role,
        expires_hours: inviteDraft.expires_hours,
      })
      setCreatedInvite(result)
      setInviteDraft({ email: '', display_name: '', role: 'user', expires_hours: 72 })
      setMessage({ kind: 'info', text: `Invitation created for ${result.email}. Copy the one-time URL below.` })
      await load()
    } catch (error) {
      setMessage({ kind: 'error', text: errorMessage(error) })
    } finally {
      setBusy(false)
    }
  }

  async function copyInvitationUrl(): Promise<void> {
    if (!createdInvite) return
    try {
      await copyText(createdInvite.registration_url)
      setMessage({ kind: 'info', text: 'Invitation URL copied.' })
    } catch (error) {
      setMessage({ kind: 'error', text: `Could not copy automatically: ${errorMessage(error)}` })
    }
  }

  return (
    <div className="grid" style={{ gap: '1rem' }}>
      {message && (
        <Toast kind={message.kind} text={message.text} onDismiss={dismissToast} />
      )}

      <section className="card">
        <h3 style={{ marginTop: 0 }}>Add a user</h3>
        <form onSubmit={(event) => void create(event)} className="grid three">
          <label><span className="muted">Username *</span>
            <input className="input" value={draft.username} required minLength={3} maxLength={100}
              onChange={(e) => setDraft({ ...draft, username: e.target.value })} /></label>
          <label><span className="muted">Display name</span>
            <input className="input" value={draft.display_name} onChange={(e) => setDraft({ ...draft, display_name: e.target.value })} /></label>
          <label><span className="muted">Email</span>
            <input className="input" type="email" value={draft.email} onChange={(e) => setDraft({ ...draft, email: e.target.value })} /></label>
          <label><span className="muted">Initial password *</span>
            <input className="input" type="password" value={draft.password} required minLength={8} maxLength={256} autoComplete="new-password"
              onChange={(e) => setDraft({ ...draft, password: e.target.value })} /></label>
          <p className="muted small wide">At least 8 characters, uppercase, number and special character. Quotes are accepted.</p>
          <label><span className="muted">Role</span>
            <select className="select" value={draft.role} onChange={(e) => setDraft({ ...draft, role: e.target.value as UserRole })}>
              {ROLES.map((role) => <option key={role} value={role}>{role} — {ROLE_HELP[role]}</option>)}
            </select></label>
          <div style={{ display: 'flex', alignItems: 'end' }}>
            <span title={directPasswordError || undefined}>
              <button className="button" type="submit" disabled={busy || directPasswordError !== null}>Create user</button>
            </span>
          </div>
        </form>
      </section>

      <section className="card">
        <h3 style={{ marginTop: 0 }}>Invite a user</h3>
        <p className="muted">
          The recipient chooses a username and password. Email, display name and role are fixed by this
          invitation. TargetHub records the e-mail but does not send an e-mail; copy the URL and share it.
        </p>
        <form onSubmit={(event) => void invite(event)} className="grid three" aria-label="invitation form">
          <label><span className="muted">Email *</span>
            <input className="input" type="email" value={inviteDraft.email} required maxLength={320}
              onChange={(e) => setInviteDraft({ ...inviteDraft, email: e.target.value })} /></label>
          <label><span className="muted">Display name</span>
            <input className="input" value={inviteDraft.display_name} maxLength={200}
              onChange={(e) => setInviteDraft({ ...inviteDraft, display_name: e.target.value })} /></label>
          <label><span className="muted">Role</span>
            <select className="select" value={inviteDraft.role}
              onChange={(e) => setInviteDraft({ ...inviteDraft, role: e.target.value as UserRole })}>
              {ROLES.map((role) => <option key={role} value={role}>{role} — {ROLE_HELP[role]}</option>)}
            </select></label>
          <label><span className="muted">Expires after</span>
            <select className="select" value={inviteDraft.expires_hours}
              onChange={(e) => setInviteDraft({ ...inviteDraft, expires_hours: Number(e.target.value) })}>
              <option value={24}>24 hours</option>
              <option value={72}>3 days</option>
              <option value={168}>7 days</option>
              <option value={336}>14 days</option>
            </select></label>
          <div style={{ display: 'flex', alignItems: 'end' }}>
            <button className="button" type="submit" disabled={busy}>Create invitation</button>
          </div>
        </form>
        {createdInvite && (
          <div className="inline-note" style={{ marginTop: '1rem' }}>
            <label><span className="muted">One-time invitation URL</span>
              <input className="input" readOnly value={createdInvite.registration_url}
                aria-label="One-time invitation URL" /></label>
            <button className="button ghost" type="button" onClick={() => void copyInvitationUrl()}>Copy URL</button>
          </div>
        )}
      </section>

      <section className="card">
        <div className="page-head">
          <div>
            <h3 style={{ margin: 0 }}>Invitations ({invitations.length})</h3>
            <span className="muted small">Auto-refreshes every 15 seconds.</span>
          </div>
          <button className="button ghost" onClick={() => void load()} disabled={loading || busy}>
            {loading ? 'Loading…' : 'Refresh'}
          </button>
        </div>
        <div className="table-wrap">
          <table className="table" aria-label="invitations">
            <thead><tr><th>Recipient</th><th>Role</th><th>Status</th><th>Expires</th><th>Created by</th><th /></tr></thead>
            <tbody>
              {invitations.map((invitation) => (
                <tr key={invitation.id}>
                  <td><strong>{invitation.email}</strong>
                    {invitation.display_name && <div className="muted small">{invitation.display_name}</div>}</td>
                  <td>{invitation.role}</td>
                  <td>{invitation.status}</td>
                  <td>{new Date(invitation.expires_at).toLocaleString()}</td>
                  <td>{invitation.created_by}</td>
                  <td>
                    <button className="button ghost" type="button"
                      disabled={busy || invitation.status !== 'active'}
                      onClick={() => void act(
                        () => revokeUserInvitation(invitation.id),
                        `Invitation for ${invitation.email} revoked.`,
                      )}>
                      Revoke
                    </button>
                  </td>
                </tr>
              ))}
              {invitations.length === 0 && <tr><td colSpan={6} className="muted">No invitations yet.</td></tr>}
            </tbody>
          </table>
        </div>
      </section>

      <section className="card">
        <div className="page-head">
          <div>
            <h3 style={{ margin: 0 }}>Users ({users.length})</h3>
            <span className="muted small">Auto-refreshes every 15 seconds and on tab focus.</span>
          </div>
          <button className="button ghost" onClick={() => void load()} disabled={loading || busy}>{loading ? 'Loading…' : 'Refresh'}</button>
        </div>
        <div className="table-wrap">
          <table className="table">
            <thead>
              <tr><th>User</th><th>Role</th><th>Status</th><th>Last login</th><th>Reset password</th><th /></tr>
            </thead>
            <tbody>
              {users.map((user) => {
                const self = auth.user?.username === user.username
                return (
                  <tr key={user.id} className={user.is_active === false ? 'muted' : ''}>
                    <td>
                      <strong>{user.username}</strong>
                      {user.display_name && <div className="muted small">{user.display_name}</div>}
                      {user.email && <div className="muted small">{user.email}</div>}
                    </td>
                    <td>
                      <select className="select" aria-label={`role of ${user.username}`} value={primaryRole(user)} disabled={busy}
                        onChange={async (e) => {
                          const nextRole = e.target.value
                          const changed = await act(
                            () => updateUser(user.id, { roles: [nextRole] }),
                            `${user.username} is now ${nextRole}.`,
                          )
                          if (changed && self && nextRole !== 'admin') {
                            await auth.refreshUser()
                            navigate('/targets', { replace: true })
                          }
                        }}>
                        {ROLES.map((role) => <option key={role} value={role}>{role}</option>)}
                      </select>
                    </td>
                    <td>
                      <button className="button ghost" type="button" disabled={busy || self}
                        title={self ? 'You cannot disable yourself' : undefined}
                        onClick={() => void act(() => updateUser(user.id, { is_active: user.is_active === false }),
                          `${user.username} ${user.is_active === false ? 'enabled' : 'disabled and signed out'}.`)}>
                        {user.is_active === false ? 'Disabled · enable' : 'Active · disable'}
                      </button>
                    </td>
                    <td>{user.last_login_at ? relativeTime(user.last_login_at) : 'never'}</td>
                    <td>
                      <div className="toolbar">
                        <input className="input narrow" type="password" placeholder="new password" maxLength={256} autoComplete="new-password"
                          aria-label={`new password for ${user.username}`} value={resets[user.id] || ''}
                          onChange={(e) => setResets({ ...resets, [user.id]: e.target.value })} />
                        <span title={passwordPolicyMessage(resets[user.id] || '') || undefined}>
                          <button className="button ghost" type="button"
                            disabled={busy || passwordPolicyMessage(resets[user.id] || '') !== null}
                            onClick={() => void act(async () => {
                              await updateUser(user.id, { password: resets[user.id] })
                              setResets({ ...resets, [user.id]: '' })
                            }, `Password for ${user.username} reset; their sessions were signed out.`)}>
                            Set
                          </button>
                        </span>
                      </div>
                    </td>
                    <td>
                      {!self && (
                        <button className="button danger" type="button" disabled={busy}
                          onClick={() => window.confirm(`Delete ${user.username}? Their history stays in the audit log.`) &&
                            void act(() => deleteUser(user.id), `${user.username} deleted.`)}>
                          Delete
                        </button>
                      )}
                    </td>
                  </tr>
                )
              })}
            </tbody>
          </table>
        </div>
      </section>
    </div>
  )
}
