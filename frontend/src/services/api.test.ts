import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import {
  clearAuthToken,
  changePassword,
  getAuthToken,
  inspectInvitation,
  listTargets,
  login,
  registerWithInvitation,
  reserveFileUpload,
  setTokens,
  setUnauthorizedHandler,
} from './api'

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), { status, headers: { 'content-type': 'application/json' } })
}

describe('login', () => {
  afterEach(() => vi.restoreAllMocks())

  it('sends credentials as form data for FastAPI OAuth login', async () => {
    const fetchMock = vi.spyOn(globalThis, 'fetch').mockResolvedValue(
      jsonResponse({ access_token: 'test-token', refresh_token: 'thr_x', token_type: 'bearer' }),
    )

    await expect(login('admin', 'admin')).resolves.toMatchObject({ access_token: 'test-token', refresh_token: 'thr_x' })

    expect(fetchMock).toHaveBeenCalledWith(
      '/api/v1/auth/token',
      expect.objectContaining({
        method: 'POST',
        headers: expect.objectContaining({ 'Content-Type': 'application/x-www-form-urlencoded' }),
      }),
    )
    const request = fetchMock.mock.calls[0][1] as RequestInit
    expect((request.body as URLSearchParams).get('username')).toBe('admin')
  })
})

describe('invitations', () => {
  afterEach(() => vi.restoreAllMocks())

  it('inspects and accepts an invite through public endpoints', async () => {
    const fetchMock = vi.spyOn(globalThis, 'fetch')
      .mockResolvedValueOnce(jsonResponse({ email: 'alice@example.com', role: 'user', expires_at: 'later' }))
      .mockResolvedValueOnce(jsonResponse({ id: 2, username: 'alice', roles: ['user'], created_at: null }, 201))

    await inspectInvitation('thi_raw')
    await registerWithInvitation({ token: 'thi_raw', username: 'alice', password: 'strongpass123' })

    expect(String(fetchMock.mock.calls[0][0])).toContain('/auth/invitations/inspect?token=thi_raw')
    expect(fetchMock.mock.calls[1][0]).toBe('/api/v1/auth/register')
    expect(JSON.parse(String(fetchMock.mock.calls[1][1]?.body))).toEqual({
      token: 'thi_raw',
      username: 'alice',
      password: 'strongpass123',
    })

  })
})

describe('file transfers', () => {
  afterEach(() => vi.restoreAllMocks())

  it('reserves metadata over JSON without exposing a target endpoint', async () => {
    const fetchMock = vi.spyOn(globalThis, 'fetch').mockResolvedValue(jsonResponse({
      transfer_id: 't1', direction: 'upload', path: '/fw.bin', name: 'fw.bin',
      size_bytes: 4, sha256: 'a'.repeat(64), status: 'reserved', created_at: '', completed_at: null,
    }, 202))
    await reserveFileUpload('s1', '/fw.bin', 4, 'a'.repeat(64))
    expect(String(fetchMock.mock.calls[0][0])).toBe(
      '/api/v1/sessions/s1/files/upload',
    )
    expect(JSON.parse(String(fetchMock.mock.calls[0][1]?.body))).toEqual({
      path: '/fw.bin', size_bytes: 4, sha256: 'a'.repeat(64),
    })
  })
})

describe('token refresh', () => {
  beforeEach(() => {
    clearAuthToken()
    localStorage.clear()
  })
  afterEach(() => {
    vi.restoreAllMocks()
    setUnauthorizedHandler(null)
  })

  it('refreshes once on 401 and retries the request with the new token', async () => {
    setTokens({ access_token: 'old', refresh_token: 'thr_old' })
    const fetchMock = vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
      const url = String(input)
      const auth = (init?.headers as Record<string, string> | undefined)?.Authorization
      if (url.endsWith('/auth/refresh')) {
        expect(JSON.parse(String(init?.body))).toEqual({ refresh_token: 'thr_old' })
        return jsonResponse({ access_token: 'new', refresh_token: 'thr_new', token_type: 'bearer' })
      }
      return auth === 'Bearer new' ? jsonResponse([]) : jsonResponse({ detail: 'Invalid or expired token' }, 401)
    })

    await expect(listTargets()).resolves.toEqual([])
    expect(getAuthToken()).toBe('new')
    expect(localStorage.getItem('th_refresh')).toBe('thr_new')
    expect(fetchMock.mock.calls.filter(([url]) => String(url).endsWith('/auth/refresh'))).toHaveLength(1)
  })

  it('concurrent 401s share a single refresh (rotating tokens must not be reused)', async () => {
    setTokens({ access_token: 'old', refresh_token: 'thr_old' })
    let refreshes = 0
    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
      if (String(input).endsWith('/auth/refresh')) {
        refreshes += 1
        await new Promise((resolve) => setTimeout(resolve, 20))
        return jsonResponse({ access_token: 'new', refresh_token: 'thr_new', token_type: 'bearer' })
      }
      const auth = (init?.headers as Record<string, string>).Authorization
      return auth === 'Bearer new' ? jsonResponse([]) : jsonResponse({ detail: 'expired' }, 401)
    })
    await Promise.all([listTargets(), listTargets(), listTargets()])
    expect(refreshes).toBe(1)
  })

  it('signs the user out when the refresh token is rejected', async () => {
    setTokens({ access_token: 'old', refresh_token: 'thr_dead' })
    const onUnauthorized = vi.fn()
    setUnauthorizedHandler(onUnauthorized)
    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input) =>
      String(input).endsWith('/auth/refresh')
        ? jsonResponse({ detail: 'refresh token expired' }, 401)
        : jsonResponse({ detail: 'expired' }, 401),
    )
    await expect(listTargets()).rejects.toMatchObject({ status: 401 })
    expect(onUnauthorized).toHaveBeenCalled()
  })

  it('does not treat an incorrect current password as an expired session', async () => {
    setTokens({ access_token: 'old', refresh_token: 'thr_old' })
    const onUnauthorized = vi.fn()
    setUnauthorizedHandler(onUnauthorized)
    const fetchMock = vi.spyOn(globalThis, 'fetch').mockResolvedValue(
      jsonResponse({ detail: 'Incorrect username or current password' }, 401),
    )

    await expect(changePassword({
      username: 'admin',
      current_password: 'wrong',
      new_password: 'new-password',
    })).rejects.toMatchObject({
      status: 401,
      message: 'Incorrect username or current password',
    })

    expect(fetchMock.mock.calls.some(([url]) => String(url).endsWith('/auth/refresh'))).toBe(false)
    expect(onUnauthorized).not.toHaveBeenCalled()
    expect(getAuthToken()).toBe('old')
  })
})
