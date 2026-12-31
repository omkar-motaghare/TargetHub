import React, { useCallback, useEffect, useState } from 'react'
import { Link, useParams } from 'react-router'

import SerialConsole from '../components/SerialConsole'
import TerminalConsole from '../components/TerminalConsole'
import FileTransferPanel from '../components/FileTransferPanel'
import Toast from '../components/Toast'
import {
  closeSession,
  executeSessionOperation,
  getSession,
  getTarget,
  listSessionOperations,
  serialLog,
} from '../services/api'
import type { ProviderResult, Session, Target } from '../services/types'
import { capabilityModeLabel, downloadText, errorMessage, prettyTime, relativeTime } from '../utils/ui'

const POWER_OPERATIONS: { op: string; label: string; confirm?: string }[] = [
  { op: 'on', label: 'Power on' },
  { op: 'off', label: 'Power off', confirm: 'Power the target off?' },
  { op: 'cycle', label: 'Power cycle', confirm: 'Power-cycle the target? It will reboot.' },
  { op: 'reset', label: 'Reset', confirm: 'Reset the target? It will reboot.' },
  { op: 'status', label: 'Refresh status' },
]

type LogLine = { at: string; text: string; ok: boolean }

function powerState(result: ProviderResult | null): string | null {
  const data = result?.data || {}
  const value = (data.power ?? data.state) as string | undefined
  return typeof value === 'string' ? value : null
}

function PowerPanel({ sessionId, operations, log }: { sessionId: string; operations: string[]; log: (line: LogLine) => void }) {
  const [state, setState] = useState<string | null>(null)
  const [confirmed, setConfirmed] = useState<boolean | null>(null)
  const [running, setRunning] = useState<string | null>(null)

  const run = useCallback(
    async (operation: string, confirmText?: string) => {
      if (confirmText && !window.confirm(confirmText)) return
      setRunning(operation)
      try {
        const result = await executeSessionOperation(sessionId, operation)
        setState(powerState(result) ?? state)
        const data = result.data || {}
        setConfirmed(typeof data.confirmed === 'boolean' ? (data.confirmed as boolean) : null)
        log({ at: new Date().toISOString(), text: `${operation}: ${result.message}`, ok: true })
      } catch (error) {
        log({ at: new Date().toISOString(), text: `${operation}: ${errorMessage(error)}`, ok: false })
      } finally {
        setRunning(null)
      }
    },
    [sessionId, log, state],
  )

  useEffect(() => {
    if (operations.includes('status')) void run('status')
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [operations.join(',')])

  return (
    <section className="card">
      <div className="page-head">
        <h3 style={{ margin: 0 }}>Power</h3>
        <span className={`power-state ${state || 'unknown'}`} aria-label="power state">
          {state ? state.toUpperCase() : 'UNKNOWN'}
          {confirmed === false && ' (unconfirmed)'}
        </span>
      </div>
      <div className="toolbar">
        {POWER_OPERATIONS.filter((item) => operations.includes(item.op)).map((item) => (
          <button key={item.op} type="button" disabled={running !== null}
            className={item.op === 'on' || item.op === 'status' ? 'button' : 'button secondary'}
            onClick={() => void run(item.op, item.confirm)}>
            {running === item.op ? `${item.label}…` : item.label}
          </button>
        ))}
      </div>
      {running && <p className="muted small">Waiting for the power system to confirm…</p>}
    </section>
  )
}

function TunnelPanel({ sessionId }: { sessionId: string }) {
  const hub = window.location.origin
  const commands = [
    { label: 'SSH', text: `targethub --url ${hub} tunnel ${sessionId} --local-port 2222\nssh -p 2222 <user>@127.0.0.1` },
    { label: 'SSH (one command)', text: `ssh -o ProxyCommand="targethub --url ${hub} tunnel ${sessionId} --stdio" <user>@board` },
    { label: 'Telnet', text: `targethub --url ${hub} tunnel ${sessionId} --local-port 2323\ntelnet 127.0.0.1 2323` },
    { label: 'GDB (debugger)', text: `targethub --url ${hub} tunnel ${sessionId} --local-port 3333\n(gdb) target remote :3333` },
  ]
  return (
    <section className="card">
      <h3 style={{ marginTop: 0 }}>Connect from your computer</h3>
      <p className="muted">
        The board is reached through the lab Agent, so nothing needs to be exposed on the network. Install the CLI
        once (<code>pip install targethub-sdk websockets</code>, then <code>targethub login</code>), then run one of these.
        Only you can use this session, and the tunnel closes when it ends.
      </p>
      {commands.map((item) => (
        <div key={item.label} style={{ marginBottom: '0.7rem' }}>
          <strong>{item.label}</strong>
          <pre className="log-console" aria-label={`${item.label} command`}>{item.text}</pre>
        </div>
      ))}
    </section>
  )
}

export default function SessionWorkspace() {
  const { sessionId = '' } = useParams()
  const [session, setSession] = useState<Session | null>(null)
  const [target, setTarget] = useState<Target | null>(null)
  const [operations, setOperations] = useState<string[]>([])
  const [log, setLog] = useState<LogLine[]>([])
  const [message, setMessage] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [, setTick] = useState(0)
  const addLog = useCallback((line: LogLine) => setLog((current) => [...current.slice(-199), line]), [])

  const load = useCallback(async () => {
    try {
      const loaded = await getSession(sessionId)
      setSession(loaded)
      getTarget(loaded.target_id).then(setTarget).catch(() => undefined)
      if (loaded.status === 'active') setOperations((await listSessionOperations(sessionId)).operations)
    } catch (error) {
      setMessage(errorMessage(error))
    }
  }, [sessionId])

  useEffect(() => {
    void load()
    const timer = window.setInterval(() => setTick((value) => value + 1), 30_000)
    return () => window.clearInterval(timer)
  }, [load])

  async function handleClose(): Promise<void> {
    setBusy(true)
    try {
      setSession(await closeSession(sessionId))
      setOperations([])
    } catch (error) {
      setMessage(errorMessage(error))
    } finally {
      setBusy(false)
    }
  }

  async function runGeneric(operation: string): Promise<void> {
    setBusy(true)
    try {
      const result = await executeSessionOperation(sessionId, operation)
      const detail = result.data && Object.keys(result.data).length ? ` ${JSON.stringify(result.data)}` : ''
      addLog({ at: new Date().toISOString(), text: `${operation}: ${result.message}${detail}`, ok: true })
    } catch (error) {
      addLog({ at: new Date().toISOString(), text: `${operation}: ${errorMessage(error)}`, ok: false })
    } finally {
      setBusy(false)
    }
  }

  const onConsoleEnded = useCallback(() => void load(), [load])

  if (!session) {
    return message ? (
      <>
        <Toast kind="error" text={message} onDismiss={() => setMessage(null)} />
        <div className="card">Session unavailable.</div>
      </>
    ) : <div className="card">Loading session…</div>
  }

  const active = session.status === 'active'
  const capability = target?.capabilities.find((item) => item.id === session.capability_id)
  const kind = session.capability_type

  return (
    <div>
      <div className="page-head">
        <div>
          <h2 className="page-title">
            {target?.name || 'Target'} · {capability?.name || kind}
          </h2>
          <p className="muted">
            {capability ? `${capabilityModeLabel(capability)} · ` : ''}
            {active ? `Session ends ${prettyTime(session.expires_at)} (${relativeTime(session.expires_at)})` : `Session ${session.status}`}
          </p>
        </div>
        <div className="toolbar">
          <Link to="/my" className="button ghost">Back</Link>
          {active && (
            <button className="button secondary" onClick={() => void handleClose()} disabled={busy} type="button">
              Close session
            </button>
          )}
        </div>
      </div>

      {message && <Toast kind="error" text={message} onDismiss={() => setMessage(null)} />}
      {capability?.mode === 'simulated' && (
        <div className="feedback info">This capability is simulated: no real hardware is being controlled.</div>
      )}
      {!active && (
        <div className="card">
          This session is {session.status}. Open a new one from My reservations.
          {kind === 'serial' && (
            <div style={{ marginTop: '0.6rem' }}>
              <button className="button ghost" type="button"
                onClick={() => void serialLog(session.id, true).then((text) => downloadText(`targethub-serial-${session.id.slice(0, 8)}.log`, text)).catch((error) => setMessage(errorMessage(error)))}>
                Download console log
              </button>
            </div>
          )}
        </div>
      )}

      {active && kind === 'serial' && <SerialConsole sessionId={session.id} onEnded={onConsoleEnded} />}
      {active && (kind === 'ssh' || kind === 'telnet') && (
        <TerminalConsole sessionId={session.id} protocol={kind} onEnded={onConsoleEnded} />
      )}
      {active && (kind === 'power' || kind === 'reset') && <PowerPanel sessionId={session.id} operations={operations} log={addLog} />}
      {active && (kind === 'tunnel' || kind === 'gdb') && <TunnelPanel sessionId={session.id} />}
      {active && (kind === 'ftp' || kind === 'sftp') && <FileTransferPanel sessionId={session.id} protocol={kind} />}
      {active && !['serial', 'power', 'reset', 'tunnel', 'gdb', 'ssh', 'telnet', 'ftp', 'sftp'].includes(kind) && (
        <section className="card">
          <h3 style={{ marginTop: 0 }}>Operations</h3>
          <div className="toolbar">
            {operations.map((operation) => (
              <button key={operation} className="button" onClick={() => void runGeneric(operation)} disabled={busy} type="button">
                {operation}
              </button>
            ))}
          </div>
        </section>
      )}

      {kind !== 'serial' && (
        <section className="card" style={{ marginTop: '0.8rem' }}>
          <h3 style={{ marginTop: 0 }}>Activity</h3>
          <pre className="log-console" aria-label="operation log">
            {log.length
              ? log.map((line) => `${line.ok ? '✓' : '✗'} [${new Date(line.at).toLocaleTimeString()}] ${line.text}`).join('\n')
              : 'No operations yet.'}
          </pre>
        </section>
      )}
    </div>
  )
}
