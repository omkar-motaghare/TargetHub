import { describe, expect, it, vi } from 'vitest'

import { HubClient, HubError } from './client'

function respond(body: unknown, status = 200): Response {
  return new Response(body === undefined ? null : JSON.stringify(body), { status })
}

function clientWith(handler: (url: string, init: RequestInit) => Response, token = 'tok') {
  const fetchMock = vi.fn(async (url: RequestInfo | URL, init?: RequestInit) => handler(String(url), init ?? {}))
  return { hub: new HubClient('http://hub.test/', token, fetchMock as unknown as typeof fetch), fetchMock }
}

describe('HubClient', () => {
  it('signs in, swaps the short access token for a personal API token and uses it', async () => {
    const { hub, fetchMock } = clientWith((url) => {
      if (url.endsWith('/auth/token')) return respond({ access_token: 'jwt' })
      if (url.endsWith('/auth/api-tokens')) return respond({ id: 'token-id', token: 'thp_long' }, 201)
      return respond([])
    }, '')
    expect(await hub.login('alice', 'pw')).toBe('thp_long')
    expect(hub.tokenId()).toBe('token-id')
    await hub.listTargets()

    const [, loginInit] = fetchMock.mock.calls[0]
    expect(String(loginInit?.body)).toBe('username=alice&password=pw&grant_type=')
    expect((fetchMock.mock.calls[1][1]?.headers as Record<string, string>).Authorization).toBe('Bearer jwt')
    const [listUrl, listInit] = fetchMock.mock.calls[2]
    expect(listUrl).toBe('http://hub.test/api/v1/targets')
    expect((listInit?.headers as Record<string, string>).Authorization).toBe('Bearer thp_long')
  })

  it('reserves a bounded window as the token owner', async () => {
    const { hub, fetchMock } = clientWith(() => respond({ id: 'r1' }))
    await hub.reserve('t1', 30)

    const body = JSON.parse(String(fetchMock.mock.calls[0][1]?.body))
    expect(body.user_id).toBeUndefined()
    expect(body.target_id).toBe('t1')
    expect(new Date(body.ends_at).getTime() - new Date(body.starts_at).getTime()).toBe(30 * 60_000)
  })

  it('lists only my active reservations', async () => {
    const { hub } = clientWith((url) =>
      url.endsWith('/auth/me')
        ? respond({ username: 'alice' })
        : respond([
            { id: 'a', target_id: 't', user_id: 'alice', status: 'active' },
            { id: 'b', target_id: 't', user_id: 'bob', status: 'active' },
            { id: 'c', target_id: 't', user_id: 'alice', status: 'released' },
          ]),
    )
    expect((await hub.myReservations()).map((r) => r.id)).toEqual(['a'])
  })

  it('reads serial text from the nested data payload', async () => {
    const { hub } = clientWith(() => respond({ data: { data_text: 'boot\r\n' } }))
    expect(await hub.serialRead('s1')).toBe('boot\r\n')
  })

  it('surfaces API errors with status and detail', async () => {
    const { hub } = clientWith(() => respond({ detail: 'Target already reserved' }, 409))
    await expect(hub.listTargets()).rejects.toMatchObject({ status: 409, message: 'Target already reserved' })
  })

  it('reports unreachable hubs with status 0', async () => {
    const hub = new HubClient('http://hub.test', 't', (async () => {
      throw new Error('ECONNREFUSED')
    }) as unknown as typeof fetch)
    const error = await hub.listTargets().catch((e: unknown) => e)
    expect(error).toBeInstanceOf(HubError)
    expect((error as HubError).status).toBe(0)
    expect((error as HubError).message).toContain('ECONNREFUSED')
  })

  it('revokes only a legacy extension-managed personal token by prefix', async () => {
    const { hub, fetchMock } = clientWith((url) => {
      if (url.endsWith('/auth/api-tokens')) {
        return respond([
          { id: 'old-vscode', name: 'vscode@machine', prefix: 'thp_old-toke', revoked_at: null },
          { id: 'manual', name: 'ci', prefix: 'thp_manual01', revoked_at: null },
        ])
      }
      return respond(undefined)
    }, 'thp_old-token-secret')

    await hub.revokeLegacyVscodeToken('thp_old-token-secret')

    expect(fetchMock.mock.calls.map(([url]) => String(url))).toEqual([
      'http://hub.test/api/v1/auth/api-tokens',
      'http://hub.test/api/v1/auth/api-tokens/old-vscode',
    ])
  })
})

describe('HubClient serial and reservations', () => {
  it('uses long reads so console output arrives as soon as it is printed', async () => {
    const { hub, fetchMock } = clientWith(() => respond({ data: { data_text: 'x' } }))
    await hub.serialRead('s1')
    expect(String(fetchMock.mock.calls[0][0])).toContain('wait_ms=2000')
  })

  it('extends and reserves a target', async () => {
    const { hub, fetchMock } = clientWith(() => respond({ id: 'r1' }))
    await hub.extend('r1', 30)
    await hub.reserve('target-1', 60)
    expect(JSON.parse(String(fetchMock.mock.calls[0][1]?.body))).toEqual({ extend_minutes: 30 })
    expect(String(fetchMock.mock.calls[1][0])).toContain('/reservations')
    expect(JSON.parse(String(fetchMock.mock.calls[1][1]?.body))).toMatchObject({ target_id: 'target-1' })
  })
})

describe('HubClient completed client surfaces', () => {
  it('closes sessions and manages waitlist and artifacts', async () => {
    const { hub, fetchMock } = clientWith(() => respond({ id: 'x', status: 'closed' }))
    await hub.closeSession('s1')
    await hub.joinWaitlist('t1', undefined, 30)
    await hub.leaveWaitlist('w1')
    await hub.deleteArtifact('a1')

    expect(fetchMock.mock.calls.map(([url]) => String(url))).toEqual([
      'http://hub.test/api/v1/sessions/s1/close',
      'http://hub.test/api/v1/waitlist',
      'http://hub.test/api/v1/waitlist/w1',
      'http://hub.test/api/v1/artifacts/a1',
    ])
  })

  it('authenticates serial and tunnel WebSockets in the first frame', async () => {
    const socket = {
      readyState: 1,
      once: vi.fn((_event: string, handler: () => void) => {
        handler()
        return socket
      }),
      on: vi.fn(() => socket),
      send: vi.fn(),
      close: vi.fn(),
    }
    const factory = vi.fn(() => socket)
    const hub = new HubClient('https://hub.test/', 'secret', fetch, factory as never)

    hub.serialWebSocket('serial 1')
    hub.tunnelWebSocket('tunnel 1')

    expect(factory.mock.calls.map(([url]) => url)).toEqual([
      'wss://hub.test/api/v1/sessions/serial%201/serial/ws',
      'wss://hub.test/api/v1/sessions/tunnel%201/tunnel/ws',
    ])
    expect(socket.send).toHaveBeenCalledTimes(2)
    expect(socket.send).toHaveBeenCalledWith(JSON.stringify({ type: 'auth', token: 'secret' }))
  })

  it('handles file-transfer open/list/upload/download/close endpoints', async () => {
    const calls: string[] = []
    const hub = new HubClient(
      'http://hub.test/',
      'tok',
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input)
        calls.push(`${init?.method ?? 'GET'} ${url}`)
        if (url.includes('/upload-content')) return new Response(JSON.stringify({ transfer_id: 'u1', status: 'staged' }))
        if (url.includes('/transfers/d1/content')) return new Response(new Uint8Array([1, 2, 3]))
        if (url.includes('/transfers/')) return new Response(JSON.stringify({ transfer_id: 'u1', status: 'completed' }))
        if (url.endsWith('/files/open')) return new Response(JSON.stringify({ connected: true, protocol: 'sftp', root: '/', session_id: 's1' }))
        if (url.includes('/files?')) return new Response(JSON.stringify({ session_id: 's1', path: '/', entries: [], truncated: false }))
        if (url.endsWith('/files/upload')) return new Response(JSON.stringify({ transfer_id: 'u1', status: 'pending' }))
        if (url.endsWith('/files/download')) return new Response(JSON.stringify({ transfer_id: 'd1', status: 'pending' }))
        if (url.endsWith('/files/close')) return new Response(JSON.stringify({ connected: false }))
        return new Response(JSON.stringify({}))
      }) as unknown as typeof fetch,
    )

    expect(await hub.openFileSession('s1', { username: 'alice', password: 'secret' })).toMatchObject({ connected: true })
    expect(await hub.listSessionFiles('s1', '/')).toMatchObject({ path: '/' })
    expect(await hub.reserveFileUpload('s1', '/fw.bin', 3, 'a'.repeat(64))).toMatchObject({ transfer_id: 'u1' })
    expect(await hub.uploadFileContent('s1', 'u1', new Uint8Array([1, 2, 3]))).toMatchObject({ status: 'staged' })
    expect(await hub.reserveFileDownload('s1', '/fw.bin')).toMatchObject({ transfer_id: 'd1' })
    expect(await hub.getFileTransfer('s1', 'u1')).toMatchObject({ status: 'completed' })
    expect(Array.from(await hub.getFileTransferContent('s1', 'd1'))).toEqual([1, 2, 3])
    expect(await hub.closeFileSession('s1')).toEqual({ connected: false })
    expect(calls).toContain('POST http://hub.test/api/v1/sessions/s1/files/open')
  })
})
