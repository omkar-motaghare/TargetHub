import React from 'react'
import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import TerminalConsole from './TerminalConsole'
import { getAuthToken, terminalSocketUrl } from '../services/api'

const terminalWrite = vi.fn()
let terminalData: ((value: string) => void) | null = null
vi.mock('@xterm/xterm', () => ({
  Terminal: class {
    cols = 80
    rows = 24
    loadAddon = vi.fn()
    open = vi.fn()
    write = terminalWrite
    clear = vi.fn()
    focus = vi.fn()
    dispose = vi.fn()
    onData(callback: (value: string) => void) {
      terminalData = callback
    }
  },
}))
vi.mock('@xterm/addon-fit', () => ({
  FitAddon: class {
    fit = vi.fn()
  },
}))
vi.mock('../services/api', () => ({
  getAuthToken: vi.fn(() => 'access-token'),
  terminalSocketUrl: vi.fn(() => 'ws://targethub/session/terminal'),
  refreshAccessToken: vi.fn(async () => true),
}))

class MockWebSocket {
  static OPEN = 1
  static CLOSED = 3
  static instances: MockWebSocket[] = []
  readyState = MockWebSocket.OPEN
  sent: (string | Uint8Array)[] = []
  onopen: (() => void) | null = null
  onmessage: ((event: MessageEvent) => void) | null = null
  onclose: (() => void) | null = null
  binaryType = ''
  constructor(public url: string) {
    MockWebSocket.instances.push(this)
  }
  send(value: string | Uint8Array) { this.sent.push(value) }
  close() { this.readyState = MockWebSocket.CLOSED }
}

describe('TerminalConsole', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    MockWebSocket.instances = []
    terminalData = null
    vi.stubGlobal('WebSocket', MockWebSocket)
    vi.stubGlobal('ResizeObserver', class {
      observe = vi.fn()
      disconnect = vi.fn()
    })
  })
  afterEach(() => {
    cleanup()
    vi.useRealTimers()
    vi.unstubAllGlobals()
  })

  it('sends token first, sends SSH credentials once, then clears the form', () => {
    render(<TerminalConsole sessionId="session-1" protocol="ssh" />)
    fireEvent.change(screen.getByLabelText('Username'), { target: { value: 'root' } })
    fireEvent.change(screen.getByLabelText('Password'), { target: { value: 'secret-password' } })
    fireEvent.click(screen.getByRole('button', { name: 'Connect' }))
    const socket = MockWebSocket.instances[0]
    socket.onopen?.()

    expect(terminalSocketUrl).toHaveBeenCalledWith('session-1')
    expect(getAuthToken).toHaveBeenCalled()
    expect(JSON.parse(socket.sent[0] as string)).toEqual({
      type: 'auth',
      token: 'access-token',
    })
    expect(JSON.parse(socket.sent[1] as string)).toMatchObject({
      type: 'connect',
      protocol: 'ssh',
      auth_mode: 'preauth',
      username: 'root',
      auth: { method: 'password', password: 'secret-password' },
    })
    expect(screen.queryByLabelText('Username')).toBeNull()
    expect(screen.queryByLabelText('Password')).toBeNull()
  })

  it('sends prompt auth mode and shows awaiting-login detail on ready', async () => {
    render(<TerminalConsole sessionId="session-1" protocol="ssh" />)
    fireEvent.change(screen.getByLabelText('Username'), { target: { value: 'root' } })
    fireEvent.change(screen.getByLabelText('Login flow'), { target: { value: 'prompt' } })
    fireEvent.click(screen.getByRole('button', { name: 'Connect' }))

    const socket = MockWebSocket.instances[0]
    socket.onopen?.()
    expect(JSON.parse(socket.sent[1] as string)).toMatchObject({
      type: 'connect',
      protocol: 'ssh',
      auth_mode: 'prompt',
      username: 'root',
      auth: { method: 'prompt' },
    })

    socket.onmessage?.({
      data: JSON.stringify({
        type: 'ready',
        protocol: 'ssh',
        resumed: false,
        awaiting_remote_login: true,
      }),
    } as MessageEvent)

    expect(await screen.findByText(/waiting for target login prompt/i)).toBeInTheDocument()
  })

  it('clears credentials while the socket is still connecting', () => {
    render(<TerminalConsole sessionId="session-1" protocol="ssh" />)
    fireEvent.change(screen.getByLabelText('Username'), { target: { value: 'root' } })
    fireEvent.change(screen.getByLabelText('Password'), { target: { value: 'secret-password' } })
    fireEvent.click(screen.getByRole('button', { name: 'Connect' }))

    expect(screen.queryByLabelText('Username')).toBeNull()
    expect(screen.queryByLabelText('Password')).toBeNull()
    expect(MockWebSocket.instances[0].onopen).not.toBeNull()
  })

  it('maps binary input/output and emits integer resize controls', () => {
    render(<TerminalConsole sessionId="session-1" protocol="telnet" />)
    fireEvent.click(screen.getByRole('button', { name: 'Connect' }))
    const socket = MockWebSocket.instances[0]
    socket.onopen?.()
    socket.onmessage?.({
      data: JSON.stringify({ type: 'ready', protocol: 'telnet', resumed: false }),
    } as MessageEvent)
    socket.onmessage?.({ data: new Uint8Array([1, 2, 255]).buffer } as MessageEvent)
    terminalData?.('hello')

    expect(terminalWrite).toHaveBeenCalledWith(new Uint8Array([1, 2, 255]))
    expect(Array.from(socket.sent.at(-1) as Uint8Array)).toEqual(Array.from(new TextEncoder().encode('hello')))
    const resize = JSON.parse(socket.sent.at(-2) as string)
    expect(resize).toEqual({ type: 'resize', cols: 80, rows: 24 })
  })

  it('resumes without replaying credentials and closes explicitly on unmount', () => {
    vi.useFakeTimers()
    const { unmount } = render(<TerminalConsole sessionId="session-1" protocol="ssh" />)
    fireEvent.change(screen.getByLabelText('Username'), { target: { value: 'root' } })
    fireEvent.change(screen.getByLabelText('Password'), { target: { value: 'one-time' } })
    fireEvent.click(screen.getByRole('button', { name: 'Connect' }))
    const first = MockWebSocket.instances[0]
    first.onopen?.()
    first.onmessage?.({
      data: JSON.stringify({ type: 'ready', protocol: 'ssh', resumed: false }),
    } as MessageEvent)
    first.onclose?.()
    vi.advanceTimersByTime(1000)
    const resumed = MockWebSocket.instances[1]
    resumed.onopen?.()

    const frames = resumed.sent.map(String).join(' ')
    expect(frames).toContain('"type":"resume"')
    expect(frames).not.toContain('one-time')
    expect(frames).not.toContain('password')
    unmount()
    expect(JSON.parse(resumed.sent.at(-1) as string)).toEqual({ type: 'close' })
  })

  it('returns to a cleared credential form when resume is unavailable', async () => {
    const { unmount } = render(<TerminalConsole sessionId="session-1" protocol="ssh" />)
    fireEvent.change(screen.getByLabelText('Username'), { target: { value: 'root' } })
    fireEvent.change(screen.getByLabelText('Password'), { target: { value: 'one-time' } })
    fireEvent.click(screen.getByRole('button', { name: 'Connect' }))
    const socket = MockWebSocket.instances[0]
    socket.onopen?.()
    socket.onmessage?.({
      data: JSON.stringify({
        type: 'closed',
        reason: 'Terminal is no longer resumable',
        resumable: false,
      }),
    } as MessageEvent)

    expect(await screen.findByLabelText('Username')).toHaveValue('')
    expect(screen.getByLabelText('Password')).toHaveValue('')
    expect(screen.getByText(/re-enter credentials|no longer resumable/i)).toBeInTheDocument()
    unmount()
  })

  it('switches SSH login flow back to preauth when prompt mode is not supported', async () => {
    render(<TerminalConsole sessionId="session-1" protocol="ssh" />)
    fireEvent.change(screen.getByLabelText('Username'), { target: { value: 'root' } })
    fireEvent.change(screen.getByLabelText('Login flow'), { target: { value: 'prompt' } })
    fireEvent.click(screen.getByRole('button', { name: 'Connect' }))

    const socket = MockWebSocket.instances[0]
    socket.onopen?.()
    socket.onmessage?.({
      data: JSON.stringify({
        type: 'closed',
        reason: 'Target does not allow SSH prompt login; use pre-auth password or key',
        resumable: false,
      }),
    } as MessageEvent)

    expect(await screen.findByLabelText('Login flow')).toHaveValue('preauth')
    expect(screen.getByLabelText('Username')).toHaveValue('')
  })

  it('reports an established terminal close as ended instead of restoring credentials', async () => {
    const onEnded = vi.fn()
    render(
      <TerminalConsole
        sessionId="session-1"
        protocol="telnet"
        onEnded={onEnded}
      />,
    )
    fireEvent.click(screen.getByRole('button', { name: 'Connect' }))
    const socket = MockWebSocket.instances[0]
    socket.onopen?.()
    socket.onmessage?.({
      data: JSON.stringify({ type: 'ready', protocol: 'telnet', resumed: false }),
    } as MessageEvent)
    socket.onmessage?.({
      data: JSON.stringify({
        type: 'closed',
        reason: 'Remote terminal closed',
        resumable: false,
      }),
    } as MessageEvent)

    expect(onEnded).toHaveBeenCalledWith('Remote terminal closed')
    expect(screen.queryByLabelText('Username')).toBeNull()
    expect(await screen.findByText('Disconnected')).toBeInTheDocument()
  })
})
