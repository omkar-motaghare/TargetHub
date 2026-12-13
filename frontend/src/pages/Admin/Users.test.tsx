import React from 'react'
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import * as api from '../../services/api'
import type { UserInvitation, UserInvitationCreated } from '../../services/types'
import AdminUsers from './Users'

const refreshUser = vi.fn()
const navigate = vi.fn()
vi.mock('../../services/api')
vi.mock('../../services/auth', () => ({
  useAuth: () => ({ user: { username: 'admin' }, refreshUser }),
}))
vi.mock('react-router', async (importOriginal) => {
  const original = await importOriginal<typeof import('react-router')>()
  return { ...original, useNavigate: () => navigate }
})

const invitation: UserInvitation = {
  id: 'inv-1',
  email: 'existing@example.com',
  display_name: null,
  role: 'user',
  created_by: 'admin',
  created_at: '2026-11-30T12:00:00Z',
  expires_at: '2026-12-03T12:00:00Z',
  used_at: null,
  revoked_at: null,
  status: 'active',
}

describe('Admin users invitations', () => {
  beforeEach(() => {
    vi.mocked(api.listUsers).mockResolvedValue([])
    vi.mocked(api.listUserInvitations).mockResolvedValue([invitation])
    vi.mocked(api.createUserInvitation).mockResolvedValue({
      ...invitation,
      id: 'inv-2',
      email: 'new@example.com',
      token: 'thi_secret',
      registration_url: 'https://hub.example.com/app/register?token=thi_secret',
    } satisfies UserInvitationCreated)
    vi.mocked(api.revokeUserInvitation).mockResolvedValue(undefined)
    refreshUser.mockResolvedValue(undefined)
  })

  afterEach(() => {
    cleanup()
    vi.clearAllMocks()
  })

  it('creates and exposes a copyable invitation URL while preserving direct user creation', async () => {
    render(<AdminUsers />)
    expect(await screen.findByRole('heading', { name: 'Add a user' })).toBeInTheDocument()
    const form = within(screen.getByRole('form', { name: 'invitation form' }))
    fireEvent.change(form.getByLabelText('Email *'), { target: { value: 'new@example.com' } })
    fireEvent.change(form.getByLabelText('Display name'), { target: { value: 'New Person' } })
    fireEvent.click(form.getByRole('button', { name: 'Create invitation' }))

    await waitFor(() =>
      expect(api.createUserInvitation).toHaveBeenCalledWith({
        email: 'new@example.com',
        display_name: 'New Person',
        role: 'user',
        expires_hours: 72,
      }),
    )
    expect(await screen.findByLabelText('One-time invitation URL')).toHaveValue(
      'https://hub.example.com/app/register?token=thi_secret',
    )
    expect(screen.getByRole('button', { name: 'Copy URL' })).toBeInTheDocument()
  })

  it('lists and revokes active invitations', async () => {
    render(<AdminUsers />)
    const table = within(await screen.findByRole('table', { name: 'invitations' }))
    expect(table.getByText('existing@example.com')).toBeInTheDocument()
    fireEvent.click(table.getByRole('button', { name: 'Revoke' }))
    await waitFor(() => expect(api.revokeUserInvitation).toHaveBeenCalledWith('inv-1'))
  })

  it('keeps password reset disabled and explains the unmet policy on hover', async () => {
    vi.mocked(api.listUsers).mockResolvedValue([{
      id: 2,
      username: 'alice',
      roles: ['user'],
      created_at: null,
    }])
    render(<AdminUsers />)
    const input = await screen.findByLabelText('new password for alice')
    fireEvent.change(input, { target: { value: 'short' } })
    const setButton = screen.getByRole('button', { name: 'Set' })
    expect(setButton).toBeDisabled()
    expect(setButton.parentElement).toHaveAttribute(
      'title',
      expect.stringMatching(/at least 8 characters.*uppercase.*number.*special character/i),
    )
  })

  it('falls back to document copy on plain HTTP', async () => {
    const writeText = vi.fn(async () => Promise.reject(new Error('denied')))
    Object.defineProperty(navigator, 'clipboard', { configurable: true, value: { writeText } })
    const execCommand = vi.fn(() => true)
    Object.defineProperty(document, 'execCommand', { configurable: true, value: execCommand })
    render(<AdminUsers />)
    const form = within(screen.getByRole('form', { name: 'invitation form' }))
    fireEvent.change(form.getByLabelText('Email *'), { target: { value: 'new@example.com' } })
    fireEvent.click(form.getByRole('button', { name: 'Create invitation' }))
    fireEvent.click(await screen.findByRole('button', { name: 'Copy URL' }))

    await waitFor(() => expect(writeText).toHaveBeenCalled())
    expect(execCommand).toHaveBeenCalledWith('copy')
    expect(await screen.findByText('Invitation URL copied.')).toBeInTheDocument()
  })

  it('refreshes users and invitations automatically', async () => {
    vi.useFakeTimers()
    try {
      render(<AdminUsers />)
      await act(async () => {
        await Promise.resolve()
      })
      expect(api.listUsers).toHaveBeenCalledTimes(1)
      expect(api.listUserInvitations).toHaveBeenCalledTimes(1)

      await act(async () => {
        vi.advanceTimersByTime(15_000)
        await Promise.resolve()
      })

      expect(api.listUsers).toHaveBeenCalledTimes(2)
      expect(api.listUserInvitations).toHaveBeenCalledTimes(2)
    } finally {
      vi.useRealTimers()
    }
  })

  it('shows action errors as a dismissible toast in the viewport', async () => {
    vi.mocked(api.listUsers).mockResolvedValue([{
      id: 2,
      username: 'admin2',
      roles: ['admin'],
      created_at: null,
    }])
    vi.mocked(api.updateUser).mockRejectedValue(new Error('cannot remove admin role from the last admin user'))
    render(<AdminUsers />)
    const role = await screen.findByLabelText('role of admin2')
    fireEvent.change(role, { target: { value: 'user' } })
    const alert = await screen.findByRole('alert')
    expect(alert).toHaveClass('toast', 'error')
    expect(alert).toHaveTextContent('cannot remove admin role from the last admin user')
    fireEvent.click(within(alert).getByRole('button', { name: 'Dismiss notification' }))
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
  })

  it('refreshes identity and leaves admin after self-demotion', async () => {
    vi.mocked(api.listUsers).mockResolvedValue([{
      id: 1,
      username: 'admin',
      roles: ['admin'],
      created_at: null,
    }])
    vi.mocked(api.updateUser).mockResolvedValue({
      id: 1,
      username: 'admin',
      roles: ['user'],
      created_at: null,
    })
    render(<AdminUsers />)
    fireEvent.change(await screen.findByLabelText('role of admin'), { target: { value: 'user' } })
    await waitFor(() => expect(refreshUser).toHaveBeenCalledTimes(1))
    expect(navigate).toHaveBeenCalledWith('/targets', { replace: true })
  })
})
