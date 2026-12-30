import React, { useCallback, useEffect, useRef, useState } from 'react'
import { FitAddon } from '@xterm/addon-fit'
import { Terminal } from '@xterm/xterm'
import '@xterm/xterm/css/xterm.css'

import { getAuthToken, refreshAccessToken, terminalSocketUrl } from '../services/api'

type TerminalState = 'credentials' | 'connecting' | 'connected' | 'reconnecting' | 'ended' | 'error'
type AuthMethod = 'password' | 'private_key'
type SshAuthMode = 'preauth' | 'prompt'
type ConnectAuth =
  | { method: 'password'; password: string }
  | { method: 'private_key'; private_key: string; passphrase?: string }
  | { method: 'prompt' }
const MAX_RECONNECTS = 6
const CONNECT_TIMEOUT_MS = 15_000

type TerminalConsoleProps = {
  sessionId: string
  protocol: 'ssh' | 'telnet'
  onEnded?: (reason: string) => void
}

type ConnectFrame = {
  type: 'connect'
  protocol: 'ssh' | 'telnet'
  cols: number
  rows: number
  auth_mode?: SshAuthMode
  username?: string
  auth?: ConnectAuth
}

export default function TerminalConsole({ sessionId, protocol, onEnded }: TerminalConsoleProps) {
  const host = useRef<HTMLDivElement>(null)
  const term = useRef<Terminal | null>(null)
  const fit = useRef<FitAddon | null>(null)
  const socket = useRef<WebSocket | null>(null)
  const reconnectTimer = useRef<number | null>(null)
  const connectionTimer = useRef<number | null>(null)
  const attempts = useRef(0)
  const ended = useRef(false)
  const ready = useRef(false)
  const refreshed = useRef(false)
  const [state, setState] = useState<TerminalState>('credentials')
  const [detail, setDetail] = useState('')
  const [username, setUsername] = useState('')
  const [method, setMethod] = useState<AuthMethod>('password')
  const [sshAuthMode, setSshAuthMode] = useState<SshAuthMode>('preauth')
  const [password, setPassword] = useState('')
  const [privateKey, setPrivateKey] = useState('')
  const [passphrase, setPassphrase] = useState('')
  const [fingerprint, setFingerprint] = useState<string | null>(null)

  const dimensions = useCallback(() => ({
    cols: Math.max(1, Math.min(500, term.current?.cols || 80)),
    rows: Math.max(1, Math.min(200, term.current?.rows || 24)),
  }), [])

  const clearCredentials = useCallback(() => {
    setUsername('')
    setPassword('')
    setPrivateKey('')
    setPassphrase('')
  }, [])

  const restoreCredentialForm = useCallback((message: string) => {
    clearCredentials()
    ended.current = false
    setFingerprint(null)
    setState('credentials')
    setDetail(message)
  }, [clearCredentials])

  const reconnect = useCallback((resume: boolean, frame?: ConnectFrame) => {
    if (ended.current) return
    setState(resume ? 'reconnecting' : 'connecting')
    const ws = new WebSocket(terminalSocketUrl(sessionId))
    let pendingFrame = frame
    socket.current = ws
    ready.current = false
    if (connectionTimer.current !== null) window.clearTimeout(connectionTimer.current)
    connectionTimer.current = window.setTimeout(() => {
      pendingFrame = undefined
      ws.close()
    }, CONNECT_TIMEOUT_MS)
    ws.binaryType = 'arraybuffer'
    ws.onopen = () => {
      try {
        ws.send(JSON.stringify({ type: 'auth', token: getAuthToken() }))
        ws.send(JSON.stringify(resume
          ? { type: 'resume', ...dimensions() }
          : pendingFrame))
      } catch {
        pendingFrame = undefined
        ws.close()
        return
      } finally {
        pendingFrame = undefined
        if (!resume) clearCredentials()
      }
    }
    ws.onmessage = (event) => {
      if (event.data instanceof ArrayBuffer || ArrayBuffer.isView(event.data)) {
        term.current?.write(new Uint8Array(event.data as ArrayBuffer))
        return
      }
      let message: {
        type: string
        reason?: string
        resumable?: boolean
        host_key_sha256?: string
        awaiting_remote_login?: boolean
      }
      try {
        message = JSON.parse(String(event.data))
      } catch {
        return
      }
      if (message.type === 'ready') {
        if (connectionTimer.current !== null) {
          window.clearTimeout(connectionTimer.current)
          connectionTimer.current = null
        }
        ready.current = true
        attempts.current = 0
        refreshed.current = false
        setState('connected')
        if (protocol === 'ssh' && message.awaiting_remote_login) {
          setDetail('Connected. Waiting for target login prompt; enter credentials in the terminal.')
        } else {
          setDetail('')
        }
        setFingerprint(message.host_key_sha256 || null)
        term.current?.focus()
        ws.send(JSON.stringify({ type: 'resize', ...dimensions() }))
      } else if (message.type === 'closed') {
        const wasReady = ready.current
        ready.current = false
        if (message.reason === 'Authentication failed' && !refreshed.current) {
          refreshed.current = true
          ws.onclose = null
          ws.close()
          void refreshAccessToken().then((ok) => {
            if (resume && ok) reconnect(true)
            else if (resume) {
              setState('error')
              setDetail('Please sign in again.')
            } else {
              setState('credentials')
              setDetail('Authentication expired. Sign in and re-enter credentials.')
            }
          })
          return
        }
        if (message.resumable) {
          ws.close()
          return
        }
        clearCredentials()
        if (!wasReady) {
          const reason = message.reason || 'Terminal was not established'
          if (reason.includes('Target does not allow SSH prompt login')) {
            setSshAuthMode('preauth')
          }
          restoreCredentialForm(
            `${reason}. Re-enter credentials.`,
          )
          return
        }
        ended.current = true
        setState('ended')
        setDetail(message.reason || 'Terminal ended')
        onEnded?.(message.reason || 'Terminal ended')
      }
    }
    ws.onclose = () => {
      pendingFrame = undefined
      if (connectionTimer.current !== null) {
        window.clearTimeout(connectionTimer.current)
        connectionTimer.current = null
      }
      if (ended.current || socket.current !== ws) return
      const wasReady = ready.current
      ready.current = false
      if (!resume && !wasReady) {
        restoreCredentialForm('Terminal connection was not established. Re-enter credentials.')
        return
      }
      if (attempts.current >= MAX_RECONNECTS) {
        setState('error')
        setDetail('Connection lost after six resume attempts. Re-enter credentials to reconnect.')
        return
      }
      attempts.current += 1
      setState('reconnecting')
      reconnectTimer.current = window.setTimeout(
        () => reconnect(true),
        Math.min(1000 * 2 ** (attempts.current - 1), 10_000),
      )
    }
  }, [clearCredentials, dimensions, onEnded, restoreCredentialForm, sessionId])

  useEffect(() => {
    const terminal = new Terminal({
      cursorBlink: true,
      fontFamily: '"JetBrains Mono", "Cascadia Mono", Consolas, monospace',
      fontSize: 13,
      scrollback: 10_000,
      theme: { background: '#0b1622', foreground: '#d7e3f0' },
    })
    const addon = new FitAddon()
    terminal.loadAddon(addon)
    if (host.current) terminal.open(host.current)
    fit.current = addon
    term.current = terminal
    try {
      addon.fit()
    } catch {
      // Hidden panels are fitted by the observer once measurable.
    }
    const observer = new ResizeObserver(() => {
      try {
        addon.fit()
      } catch {
        return
      }
      if (ready.current && socket.current?.readyState === WebSocket.OPEN) {
        socket.current.send(JSON.stringify({ type: 'resize', ...dimensions() }))
      }
    })
    if (host.current) observer.observe(host.current)
    terminal.onData((data) => {
      if (!ready.current || socket.current?.readyState !== WebSocket.OPEN) return
      socket.current.send(new TextEncoder().encode(data))
    })
    const onResize = () => {
      try {
        addon.fit()
      } catch {
        return
      }
      if (ready.current && socket.current?.readyState === WebSocket.OPEN) {
        socket.current.send(JSON.stringify({ type: 'resize', ...dimensions() }))
      }
    }
    window.addEventListener('resize', onResize)
    return () => {
      ended.current = true
      if (reconnectTimer.current !== null) window.clearTimeout(reconnectTimer.current)
      if (connectionTimer.current !== null) window.clearTimeout(connectionTimer.current)
      window.removeEventListener('resize', onResize)
      observer.disconnect()
      const ws = socket.current
      if (ws?.readyState === WebSocket.OPEN) ws.send(JSON.stringify({ type: 'close' }))
      if (ws) ws.onclose = null
      ws?.close()
      socket.current = null
      terminal.dispose()
    }
  }, [dimensions])

  async function readKey(file: File | null): Promise<void> {
    if (file) setPrivateKey(await file.text())
  }

  function connect(event: React.FormEvent): void {
    event.preventDefault()
    ended.current = false
    attempts.current = 0
    const frame: ConnectFrame = {
      type: 'connect',
      protocol,
      ...dimensions(),
      ...(protocol === 'ssh' ? {
        auth_mode: sshAuthMode,
        username,
        ...(sshAuthMode === 'prompt'
          ? { auth: { method: 'prompt' as const } }
          : {
              auth: method === 'password'
                ? { method, password }
                : { method, private_key: privateKey, ...(passphrase ? { passphrase } : {}) },
            }),
      } : {}),
    }
    clearCredentials()
    reconnect(false, frame)
  }

  function disconnect(): void {
    ended.current = true
    if (socket.current?.readyState === WebSocket.OPEN) {
      socket.current.send(JSON.stringify({ type: 'close' }))
      socket.current.close()
    }
    setState('ended')
    setDetail('Disconnected')
    onEnded?.('Disconnected')
  }

  const label: Record<TerminalState, string> = {
    credentials: 'Ready to connect',
    connecting: 'Connecting…',
    connected: 'Connected',
    reconnecting: 'Reconnecting…',
    ended: 'Disconnected',
    error: 'Disconnected',
  }

  return (
    <section className="card">
      <div className="page-head">
        <h3 style={{ margin: 0 }}>{protocol === 'ssh' ? 'SSH terminal' : 'Telnet terminal'}</h3>
        <div className="toolbar">
          <span className={`status-pill ${state}`} aria-live="polite">{label[state]}</span>
          <button className="button ghost" type="button" onClick={() => term.current?.clear()}>Clear</button>
          {state === 'connected' && (
            <button className="button secondary" type="button" onClick={disconnect}>Disconnect</button>
          )}
          {state === 'error' && (
            <button className="button secondary" type="button" onClick={() => { ended.current = false; setState('credentials') }}>
              Re-enter credentials
            </button>
          )}
        </div>
      </div>
      {detail && <p className="muted small" role="status">{detail}</p>}
      {state === 'credentials' && (
        <form className="terminal-credentials" onSubmit={connect}>
          {protocol === 'ssh' ? (
            <>
              <label>
                Username
                <input className="input" value={username} onChange={(event) => setUsername(event.target.value)} required />
              </label>
              <label>
                Login flow
                <select className="input" value={sshAuthMode} onChange={(event) => setSshAuthMode(event.target.value as SshAuthMode)}>
                  <option value="preauth">Provide credentials before connect</option>
                  <option value="prompt">Use target login prompt</option>
                </select>
              </label>
              <label>
                Authentication
                <select
                  className="input"
                  value={method}
                  disabled={sshAuthMode === 'prompt'}
                  onChange={(event) => setMethod(event.target.value as AuthMethod)}
                >
                  <option value="password">Password</option>
                  <option value="private_key">Private key</option>
                </select>
              </label>
              {sshAuthMode === 'prompt' ? (
                <p className="muted small">TargetHub opens SSH with username only. The board prompts for password in-terminal.</p>
              ) : method === 'password' ? (
                <label>
                  Password
                  <input className="input" type="password" value={password} onChange={(event) => setPassword(event.target.value)} required />
                </label>
              ) : (
                <>
                  <label>
                    Private key file
                    <input className="input" type="file" onChange={(event) => void readKey(event.target.files?.[0] || null)} />
                  </label>
                  <label>
                    PEM / OpenSSH private key
                    <textarea className="input mono terminal-key" value={privateKey} onChange={(event) => setPrivateKey(event.target.value)} required />
                  </label>
                  <label>
                    Passphrase
                    <input className="input" type="password" value={passphrase} onChange={(event) => setPassphrase(event.target.value)} />
                  </label>
                </>
              )}
            </>
          ) : <p className="muted">Login prompts are provided by the target and streamed directly into the terminal.</p>}
          <p className="muted small">Credentials are used for one connection only, cleared immediately, and are never saved by TargetHub.</p>
          <button className="button" type="submit">Connect</button>
        </form>
      )}
      {fingerprint && protocol === 'ssh' && <p className="muted small mono">Agent-verified host key: {fingerprint}</p>}
      <div className="terminal-host" ref={host} aria-label={`${protocol} terminal`} />
      {protocol === 'ssh' && (
        <p className="muted small">The Agent verifies its configured host-key pin. TargetHub does not silently trust unknown hosts.</p>
      )}
    </section>
  )
}
