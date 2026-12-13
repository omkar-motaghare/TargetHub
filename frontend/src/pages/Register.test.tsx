import React from 'react'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter } from 'react-router'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import * as api from '../services/api'
import Register from './Register'

const auth = vi.hoisted(() => ({ login: vi.fn() }))

vi.mock('../services/api')
vi.mock('../services/auth', () => ({ useAuth: () => auth }))

const invitation = {
  email: 'alice@example.com',
  display_name: 'Alice Example',
  role: 'viewer' as const,
  expires_at: '2026-12-01T12:00:00Z',
}

describe('Register', () => {
  beforeEach(() => {
    vi.mocked(api.inspectInvitation).mockResolvedValue(invitation)
    vi.mocked(api.registerWithInvitation).mockResolvedValue({
      id: 2,
      username: 'alice',
      roles: ['viewer'],
      created_at: null,
    })
    auth.login.mockResolvedValue(undefined)
  })

  afterEach(() => {
    cleanup()
    vi.clearAllMocks()
  })

  it('inspects the token and creates an account with a locked invitation scope', async () => {
    render(
      <MemoryRouter initialEntries={['/register?token=thi_secret']}>
        <Register />
      </MemoryRouter>,
    )

    expect(await screen.findByText('alice@example.com')).toBeInTheDocument()
    expect(screen.getByText('Alice Example')).toBeInTheDocument()
    expect(screen.getByText('viewer')).toBeInTheDocument()
    fireEvent.change(screen.getByLabelText('Username'), { target: { value: 'alice' } })
    fireEvent.change(screen.getByLabelText('Password (min. 8 characters)'), {
      target: { value: 'Strongpass123!' },
    })
    fireEvent.change(screen.getByLabelText('Confirm password'), {
      target: { value: 'Strongpass123!' },
    })
    fireEvent.click(screen.getByRole('button', { name: 'Create account' }))

    await waitFor(() =>
      expect(api.registerWithInvitation).toHaveBeenCalledWith({
        token: 'thi_secret',
        username: 'alice',
        password: 'Strongpass123!',
      }),
    )
    expect(auth.login).toHaveBeenCalledWith('alice', 'Strongpass123!')
  })

  it('rejects a password confirmation mismatch without accepting the invitation', async () => {
    render(
      <MemoryRouter initialEntries={['/register?token=thi_secret']}>
        <Register />
      </MemoryRouter>,
    )
    await screen.findByText('alice@example.com')
    fireEvent.change(screen.getByLabelText('Username'), { target: { value: 'alice' } })
    fireEvent.change(screen.getByLabelText('Password (min. 8 characters)'), {
      target: { value: 'Strongpass123!' },
    })
    fireEvent.change(screen.getByLabelText('Confirm password'), {
      target: { value: 'Different123!' },
    })
    fireEvent.click(screen.getByRole('button', { name: 'Create account' }))
    expect(await screen.findByText('Passwords do not match.')).toBeInTheDocument()
    expect(api.registerWithInvitation).not.toHaveBeenCalled()
  })

  it('shows a safe invalid-invitation state', async () => {
    vi.mocked(api.inspectInvitation).mockRejectedValue(new Error('Invitation not found or expired'))
    render(
      <MemoryRouter initialEntries={['/register?token=thi_invalid']}>
        <Register />
      </MemoryRouter>,
    )
    expect(await screen.findByText('Invitation not found or expired')).toBeInTheDocument()
    expect(screen.getByLabelText('Invitation URL')).toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'Return to sign in' })).toBeInTheDocument()
  })

  it('accepts a pasted invitation URL when registration was opened without a token', async () => {
    render(
      <MemoryRouter initialEntries={['/register']}>
        <Register />
      </MemoryRouter>,
    )
    fireEvent.change(screen.getByLabelText('Invitation URL'), {
      target: {
        value: 'http://10.91.123.145:5051/app/register?token=thi_pasted',
      },
    })
    fireEvent.click(screen.getByRole('button', { name: 'Continue' }))

    await waitFor(() => expect(api.inspectInvitation).toHaveBeenCalledWith('thi_pasted'))
    expect(await screen.findByText('alice@example.com')).toBeInTheDocument()
  })

  it('explains how to use the invitation form for malformed input', async () => {
    render(
      <MemoryRouter initialEntries={['/register']}>
        <Register />
      </MemoryRouter>,
    )
    fireEvent.change(screen.getByLabelText('Invitation URL'), { target: { value: 'not-a-link' } })
    fireEvent.click(screen.getByRole('button', { name: 'Continue' }))
    expect(
      await screen.findByText('Paste the complete invitation URL supplied by your administrator.'),
    ).toBeInTheDocument()
    expect(api.inspectInvitation).not.toHaveBeenCalled()
  })
})
