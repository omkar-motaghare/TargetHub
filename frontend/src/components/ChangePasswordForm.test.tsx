import React from 'react'
import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'

import { ApiError } from '../services/api'
import * as api from '../services/api'
import ChangePasswordForm from './ChangePasswordForm'

vi.mock('../services/api', async (importOriginal) => {
  const original = await importOriginal<typeof api>()
  return { ...original, changePassword: vi.fn() }
})

afterEach(() => {
  cleanup()
  vi.clearAllMocks()
})

it('shows an incorrect-current-password message without session-expiry wording', async () => {
  vi.mocked(api.changePassword).mockRejectedValue(
    new ApiError(401, 'Incorrect username or current password'),
  )
  render(<ChangePasswordForm initialUsername="alice" />)
  fireEvent.change(screen.getByLabelText('Current password'), { target: { value: 'wrong' } })
  fireEvent.change(screen.getByLabelText('New password'), { target: { value: 'New-password123!' } })
  fireEvent.change(screen.getByLabelText('Confirm new password'), { target: { value: 'New-password123!' } })
  fireEvent.click(screen.getByRole('button', { name: 'Change password' }))

  expect(await screen.findByText('Incorrect username or current password')).toBeInTheDocument()
  expect(screen.queryByText(/session expired/i)).not.toBeInTheDocument()
})

it('explains every missing password-policy requirement', async () => {
  render(<ChangePasswordForm initialUsername="alice" />)
  fireEvent.change(screen.getByLabelText('Current password'), { target: { value: 'Current123!' } })
  fireEvent.change(screen.getByLabelText('New password'), { target: { value: 'lower' } })
  fireEvent.change(screen.getByLabelText('Confirm new password'), { target: { value: 'lower' } })
  fireEvent.click(screen.getByRole('button', { name: 'Change password' }))

  expect(
    await screen.findByText(/at least 8 characters, an uppercase letter, a number, a special character/i),
  ).toBeInTheDocument()
  expect(api.changePassword).not.toHaveBeenCalled()
})
