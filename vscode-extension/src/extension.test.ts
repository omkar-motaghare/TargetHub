import { beforeEach, describe, expect, it, vi } from 'vitest'
import { __reset, state } from 'vscode'

import { HubClient } from './client'
import { activate, deactivate, serialTerminal, signOut } from './extension'

vi.mock('node:fs/promises', () => {
  const files = new Map<string, string>()
  return {
    mkdir: vi.fn(async () => undefined),
    readFile: vi.fn(async (path: string) => {
      const key = String(path)
      if (!files.has(key)) {
        const error = Object.assign(new Error('ENOENT'), { code: 'ENOENT' })
        throw error
      }
      return files.get(key)
    }),
    writeFile: vi.fn(async (path: string, data: string) => {
      files.set(String(path), String(data))
    }),
    __files: files,
  }
})

class FakeSocket {
  private handlers = new Map<string, Array<(...args: unknown[]) => void>>()
  sent: unknown[] = []
  readyState = 1

  on(event: string, handler: (...args: unknown[]) => void) {
    this.handlers.set(event, [...(this.handlers.get(event) ?? []), handler])
    return this
  }

  once(event: string, handler: (...args: unknown[]) => void) {
    const wrapped = (...args: unknown[]) => {
      this.handlers.set(event, (this.handlers.get(event) ?? []).filter((item) => item !== wrapped))
      handler(...args)
    }
    return this.on(event, wrapped)
  }

  send(data: unknown) {
    this.sent.push(data)
  }

  close() {
    this.emit('close')
  }

  emit(event: string, ...args: unknown[]) {
    for (const handler of this.handlers.get(event) ?? []) handler(...args)
  }

  listenerCount(event: string) {
    return this.handlers.get(event)?.length ?? 0
  }
}

beforeEach(() => {
  __reset()
  vi.restoreAllMocks()
})

it('tracks and revokes a VS Code token, clearing secrets even if revocation fails', async () => {
  const values = new Map([
    ['targethub.token', 'thp_secret'],
    ['targethub.tokenId', 'api-token-id'],
  ])
  const context = {
    secrets: {
      get: vi.fn(async (key: string) => values.get(key)),
      delete: vi.fn(async (key: string) => values.delete(key)),
    },
  }
  const hub = { revokeApiToken: vi.fn(async () => Promise.reject(new Error('offline'))) }
  await expect(signOut(context as never, hub as unknown as HubClient)).rejects.toThrow('offline')
  expect(hub.revokeApiToken).toHaveBeenCalledWith('api-token-id')
  expect(values.size).toBe(0)
})

it('clears VS Code secrets when token metadata cannot be read', async () => {
  const deleted: string[] = []
  const context = {
    secrets: {
      get: vi.fn(async () => Promise.reject(new Error('storage unavailable'))),
      delete: vi.fn(async (key: string) => {
        deleted.push(key)
      }),
    },
  }
  await expect(
    signOut(context as never, { revokeApiToken: vi.fn() } as unknown as HubClient),
  ).rejects.toThrow('storage unavailable')
  expect(deleted).toEqual(['targethub.token', 'targethub.tokenId'])
})

it('revokes a legacy VS Code token when token id metadata is absent', async () => {
  const values = new Map([['targethub.token', 'thp_legacy-secret']])
  const context = {
    secrets: {
      get: vi.fn(async (key: string) => values.get(key)),
      delete: vi.fn(async (key: string) => values.delete(key)),
    },
  }
  const hub = {
    revokeApiToken: vi.fn(),
    revokeLegacyVscodeToken: vi.fn(async () => undefined),
  }

  await signOut(context as never, hub as unknown as HubClient)

  expect(hub.revokeLegacyVscodeToken).toHaveBeenCalledWith('thp_legacy-secret')
  expect(values.size).toBe(0)
})

describe('serial pseudo-terminal', () => {
  it('prefers WebSocket output and sends raw input as protocol messages', async () => {
    const socket = new FakeSocket()
    const hub = new HubClient(
      'http://hub.test',
      'token',
      vi.fn(async () => new Response(JSON.stringify({ message: 'open', data: {} }))) as unknown as typeof fetch,
      (() => socket) as never,
    )
    const terminal = serialTerminal(hub, 's1', 'BOARD')
    const output = vi.fn()
    terminal.onDidWrite(output)
    terminal.open?.()
    await vi.waitFor(() => expect(socket.listenerCount('open')).toBe(1))
    socket.emit('open')
    await vi.waitFor(() => expect(socket.sent).toEqual([JSON.stringify({ type: 'auth', token: 'token' })]))

    socket.emit('message', Buffer.from(JSON.stringify({ type: 'ready', session_id: 's1' })))
    socket.emit('message', Buffer.from(JSON.stringify({ type: 'output', data: 'boot\r\n' })))
    terminal.handleInput?.('help\r')

    expect(output).toHaveBeenCalledWith('boot\r\n')
    expect(socket.sent.at(-1)).toBe(JSON.stringify({ type: 'input', data: 'help\r' }))
    terminal.close?.()
  })

  it('falls back to REST when the WebSocket cannot connect', async () => {
    const socket = new FakeSocket()
    let reads = 0
    const hub = {
      execute: vi.fn(async () => ({ message: 'open' })),
      serialWebSocket: vi.fn(() => socket),
      serialRead: vi.fn(async () => {
        reads += 1
        return reads === 1 ? 'fallback output' : await new Promise<string>(() => {})
      }),
      serialWrite: vi.fn(async () => ({})),
    }
    const terminal = serialTerminal(hub as unknown as HubClient, 's1', 'BOARD')
    const output = vi.fn()
    terminal.onDidWrite(output)
    terminal.open?.()
    await vi.waitFor(() => expect(hub.serialWebSocket).toHaveBeenCalled())
    socket.emit('error', new Error('unavailable'))
    await vi.waitFor(() => expect(output).toHaveBeenCalledWith('fallback output'))
    terminal.handleInput?.('x')
    expect(hub.serialWrite).toHaveBeenCalledWith('s1', 'x')
    terminal.close?.()
  })
})

it('wires the close-session command to the client handler', async () => {
  const requests: string[] = []
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      requests.push(`${init?.method ?? 'GET'} ${url}`)
      if (url.endsWith('/sessions')) {
        return new Response(JSON.stringify([{ id: 's1', target_id: 't1', capability_type: 'serial', status: 'active' }]))
      }
      return new Response(JSON.stringify({ id: 's1', status: 'closed' }))
    }),
  )
  const stored = new Map([['targethub.token', 'token']])
  const context = {
    secrets: {
      get: vi.fn(async (key: string) => stored.get(key)),
      store: vi.fn(),
      delete: vi.fn(),
    },
    subscriptions: [],
  }
  activate(context as never)
  state.picks.push({ label: 'serial: t1', description: 's1', id: 's1' })
  await state.commands.get('targethub.closeSession')?.()
  expect(requests).toContain('POST http://127.0.0.1:5051/api/v1/sessions/s1/close')
  expect(state.information).toContain('TargetHub: closed serial: t1')
})

it('does not replace a valid stored credential when an entered API token is rejected', async () => {
  const values = new Map([['targethub.token', 'thp_existing-valid']])
  const store = vi.fn(async (key: string, value: string) => {
    values.set(key, value)
  })
  const context = {
    secrets: {
      get: vi.fn(async (key: string) => values.get(key)),
      store,
      delete: vi.fn(),
    },
    subscriptions: [],
  }
  vi.stubGlobal(
    'fetch',
    vi.fn(async () => new Response(JSON.stringify({ detail: 'Invalid token' }), { status: 401 })),
  )
  activate(context as never)
  state.inputs.push('thp_invalid')

  await state.commands.get('targethub.useToken')?.()

  expect(store).not.toHaveBeenCalled()
  expect(values.get('targethub.token')).toBe('thp_existing-valid')
})

it('registers new file-transfer and debugger commands', () => {
  const context = {
    secrets: {
      get: vi.fn(async () => undefined),
      store: vi.fn(),
      delete: vi.fn(),
    },
    subscriptions: [],
  }
  activate(context as never)
  expect(state.commands.has('targethub.files')).toBe(true)
  expect(state.commands.has('targethub.debugger')).toBe(true)
})

it('runs debugger flow with deploy, tunnel and launch configuration', async () => {
  const fs = await import('node:fs/promises') as unknown as { __files: Map<string, string> }
  fs.__files.clear()

  const requests: string[] = []
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      const method = init?.method ?? 'GET'
      requests.push(`${method} ${url}`)
      if (url.endsWith('/auth/me')) return new Response(JSON.stringify({ username: 'omkar' }))
      if (url.endsWith('/targets')) return new Response(JSON.stringify([{ id: 't1', name: 'BOARD-1', enabled: true }]))
      if (url.includes('/reservations?status=active')) {
        return new Response(JSON.stringify([{ id: 'r1', target_id: 't1', user_id: 'omkar', status: 'active', ends_at: '2030-01-01T00:00:00Z' }]))
      }
      if (url.endsWith('/artifacts')) return new Response(JSON.stringify([{ id: 'a1', name: 'fw.bin', size_bytes: 10, description: 'fw' }]))
      if (url.endsWith('/sessions') && method === 'POST') {
        const body = JSON.parse(String(init?.body || '{}'))
        return new Response(JSON.stringify({ id: body.capability_type === 'deploy' ? 's-deploy' : 's-gdb', target_id: 't1', capability_type: body.capability_type, status: 'active' }))
      }
      if (url.endsWith('/execute')) return new Response(JSON.stringify({ message: 'ok', data: {} }))
      if (url.endsWith('/sessions/s-deploy/close') || url.endsWith('/sessions/s-gdb/close')) {
        return new Response(JSON.stringify({ id: 'closed', status: 'closed' }))
      }
      if (url.endsWith('/sessions')) return new Response(JSON.stringify([]))
      return new Response(JSON.stringify({}))
    }),
  )

  const context = {
    secrets: {
      get: vi.fn(async () => 'token'),
      store: vi.fn(),
      delete: vi.fn(),
    },
    subscriptions: [],
  }
  activate(context as never)

  state.picks.push({ label: 'BOARD-1', id: 'r1' })
  state.picks.push({ label: 'Deploy from artifact' })
  state.picks.push({ label: 'fw.bin', id: 'a1' })
  state.inputs.push('${workspaceFolder}/build/firmware.elf')

  await state.commands.get('targethub.debugger')?.()

  expect(state.debugStarts.length).toBe(1)
  expect(state.debugStarts[0].config).toBe('TargetHub Debug BOARD-1')
  const launch = fs.__files.get('/workspace/.vscode/launch.json')
  expect(launch).toContain('"type": "cortex-debug"')
  expect(launch).toContain('"servertype": "external"')
  expect(launch).toContain('"gdbTarget": "127.0.0.1:')
  expect(launch).toContain('"executable": "${workspaceFolder}/build/firmware.elf"')
  expect(requests.some((entry) => entry.includes('/sessions/s-deploy/close'))).toBe(true)
})

it('cleans up gdb session when VS Code debug start fails', async () => {
  state.debugStartResult = false
  const fs = await import('node:fs/promises') as unknown as { __files: Map<string, string> }
  fs.__files.clear()

  const requests: string[] = []
  vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input)
    requests.push(`${init?.method ?? 'GET'} ${url}`)
    if (url.endsWith('/auth/me')) return new Response(JSON.stringify({ username: 'omkar' }))
    if (url.endsWith('/targets')) return new Response(JSON.stringify([{ id: 't1', name: 'BOARD-1', enabled: true }]))
    if (url.includes('/reservations?status=active')) return new Response(JSON.stringify([{ id: 'r1', target_id: 't1', user_id: 'omkar', status: 'active' }]))
    if (url.endsWith('/sessions') && (init?.method ?? 'GET') === 'POST') {
      return new Response(JSON.stringify({ id: 's-gdb', target_id: 't1', capability_type: 'gdb', status: 'active' }))
    }
    if (url.endsWith('/sessions/s-gdb/close')) return new Response(JSON.stringify({ id: 's-gdb', status: 'closed' }))
    return new Response(JSON.stringify([]))
  }))

  const context = {
    secrets: { get: vi.fn(async () => 'token'), store: vi.fn(), delete: vi.fn() },
    subscriptions: [],
  }
  activate(context as never)
  state.picks.push({ label: 'BOARD-1', id: 'r1' })
  state.picks.push({ label: 'Skip deploy' })
  state.inputs.push('${workspaceFolder}/build/firmware.elf')

  await state.commands.get('targethub.debugger')?.()
  expect(requests.some((entry) => entry.includes('/sessions/s-gdb/close'))).toBe(true)
})

it('rejects malformed launch.json without erasing it', async () => {
  const fs = await import('node:fs/promises') as unknown as { __files: Map<string, string>; writeFile: any }
  fs.__files.clear()
  fs.__files.set('/workspace/.vscode/launch.json', '{oops')
  const writeSpy = vi.mocked(fs.writeFile)
  writeSpy.mockClear()

  vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input)
    if (url.endsWith('/auth/me')) return new Response(JSON.stringify({ username: 'omkar' }))
    if (url.endsWith('/targets')) return new Response(JSON.stringify([{ id: 't1', name: 'BOARD-1', enabled: true }]))
    if (url.includes('/reservations?status=active')) return new Response(JSON.stringify([{ id: 'r1', target_id: 't1', user_id: 'omkar', status: 'active' }]))
    if (url.endsWith('/sessions') && (init?.method ?? 'GET') === 'POST') return new Response(JSON.stringify({ id: 's-gdb', target_id: 't1', capability_type: 'gdb', status: 'active' }))
    if (url.endsWith('/sessions/s-gdb/close')) return new Response(JSON.stringify({ id: 's-gdb', status: 'closed' }))
    return new Response(JSON.stringify([]))
  }))

  const context = {
    secrets: { get: vi.fn(async () => 'token'), store: vi.fn(), delete: vi.fn() },
    subscriptions: [],
  }
  activate(context as never)
  state.picks.push({ label: 'BOARD-1', id: 'r1' })
  state.picks.push({ label: 'Skip deploy' })
  state.inputs.push('${workspaceFolder}/build/firmware.elf')

  await state.commands.get('targethub.debugger')?.()
  expect(writeSpy).not.toHaveBeenCalled()
})

it('cleans up on debug termination and extension deactivation', async () => {
  const fs = await import('node:fs/promises') as unknown as { __files: Map<string, string> }
  fs.__files.clear()

  const requests: string[] = []
  vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input)
    requests.push(`${init?.method ?? 'GET'} ${url}`)
    if (url.endsWith('/auth/me')) return new Response(JSON.stringify({ username: 'omkar' }))
    if (url.endsWith('/targets')) return new Response(JSON.stringify([{ id: 't1', name: 'BOARD-1', enabled: true }]))
    if (url.includes('/reservations?status=active')) return new Response(JSON.stringify([{ id: 'r1', target_id: 't1', user_id: 'omkar', status: 'active' }]))
    if (url.endsWith('/sessions') && (init?.method ?? 'GET') === 'POST') return new Response(JSON.stringify({ id: 's-gdb', target_id: 't1', capability_type: 'gdb', status: 'active' }))
    if (url.endsWith('/sessions/s-gdb/close')) return new Response(JSON.stringify({ id: 's-gdb', status: 'closed' }))
    return new Response(JSON.stringify([]))
  }))

  const context = {
    secrets: { get: vi.fn(async () => 'token'), store: vi.fn(), delete: vi.fn() },
    subscriptions: [],
  }
  activate(context as never)
  state.picks.push({ label: 'BOARD-1', id: 'r1' })
  state.picks.push({ label: 'Skip deploy' })
  state.inputs.push('${workspaceFolder}/build/firmware.elf')
  await state.commands.get('targethub.debugger')?.()

  state.debugTerminateListeners[0]?.({ name: 'TargetHub Debug BOARD-1' })
  await vi.waitFor(() => expect(requests.some((entry) => entry.includes('/sessions/s-gdb/close'))).toBe(true))

  await deactivate()
})
