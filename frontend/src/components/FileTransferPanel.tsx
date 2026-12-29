import React, { useCallback, useEffect, useRef, useState } from 'react'

import {
  closeFileSession,
  getFileTransfer,
  getFileTransferContent,
  listSessionFiles,
  openFileSession,
  reserveFileDownload,
  reserveFileUpload,
  sha256File,
  uploadFileContent,
} from '../services/api'
import type { FileEntry, FileTransfer, FileTransferProtocol } from '../services/types'
import { errorMessage } from '../utils/ui'

const TERMINAL_STATES = new Set(['completed', 'failed', 'cancelled', 'expired', 'ready'])

function fileSize(bytes: number | null): string {
  if (bytes == null) return '—'
  if (bytes >= 1_048_576) return `${(bytes / 1_048_576).toFixed(1)} MiB`
  if (bytes >= 1024) return `${(bytes / 1024).toFixed(1)} KiB`
  return `${bytes} B`
}

function parentPath(path: string): string {
  if (path === '/') return '/'
  return path.slice(0, path.lastIndexOf('/')) || '/'
}

function joinPath(path: string, name: string): string {
  return path === '/' ? `/${name}` : `${path}/${name}`
}

async function waitForTransfer(
  sessionId: string,
  initial: FileTransfer,
): Promise<FileTransfer> {
  let current = initial
  while (!TERMINAL_STATES.has(current.status)) {
    await new Promise((resolve) => window.setTimeout(resolve, 1000))
    current = await getFileTransfer(sessionId, current.transfer_id)
  }
  return current
}

export default function FileTransferPanel({
  sessionId,
  protocol,
}: {
  sessionId: string
  protocol: FileTransferProtocol
}) {
  const [connected, setConnected] = useState(false)
  const [path, setPath] = useState('/')
  const [entries, setEntries] = useState<FileEntry[]>([])
  const [truncated, setTruncated] = useState(false)
  const [username, setUsername] = useState('')
  const [password, setPassword] = useState('')
  const [privateKey, setPrivateKey] = useState('')
  const [passphrase, setPassphrase] = useState('')
  const [keyMode, setKeyMode] = useState(false)
  const [busy, setBusy] = useState<string | null>(null)
  const [message, setMessage] = useState<string | null>(null)
  const connectedRef = useRef(false)

  const clearSecrets = useCallback(() => {
    setPassword('')
    setPrivateKey('')
    setPassphrase('')
  }, [])

  const refresh = useCallback(async (nextPath = path) => {
    const listing = await listSessionFiles(sessionId, nextPath)
    setPath(listing.path)
    setEntries(listing.entries)
    setTruncated(listing.truncated)
  }, [path, sessionId])

  useEffect(() => {
    connectedRef.current = connected
  }, [connected])

  useEffect(() => () => {
    clearSecrets()
    if (connectedRef.current) void closeFileSession(sessionId).catch(() => undefined)
  }, [clearSecrets, sessionId])

  async function connect(event: React.FormEvent): Promise<void> {
    event.preventDefault()
    setBusy('Connecting')
    setMessage(null)
    try {
      await openFileSession(sessionId, {
        username,
        ...(keyMode ? { private_key: privateKey, passphrase } : { password }),
      })
      setConnected(true)
      await refresh('/')
      setMessage(null)
    } catch (error) {
      setMessage(errorMessage(error))
      setConnected(false)
    } finally {
      clearSecrets()
      setBusy(null)
    }
  }

  async function disconnect(): Promise<void> {
    setBusy('Disconnecting')
    try {
      await closeFileSession(sessionId)
      setConnected(false)
      setEntries([])
      setPath('/')
    } catch (error) {
      setMessage(errorMessage(error))
    } finally {
      clearSecrets()
      setBusy(null)
    }
  }

  async function upload(file: File | undefined): Promise<void> {
    if (!file) return
    setBusy(`Uploading ${file.name}`)
    setMessage(null)
    try {
      const remotePath = joinPath(path, file.name)
      const checksum = await sha256File(file)
      const reserved = await reserveFileUpload(sessionId, remotePath, file.size, checksum)
      await uploadFileContent(sessionId, reserved.transfer_id, file)
      const completed = await waitForTransfer(sessionId, reserved)
      if (completed.status !== 'completed') {
        throw new Error(`Upload ended with status ${completed.status}`)
      }
      setMessage(`Uploaded ${file.name}`)
      await refresh()
    } catch (error) {
      setMessage(errorMessage(error))
    } finally {
      setBusy(null)
    }
  }

  async function download(entry: FileEntry): Promise<void> {
    setBusy(`Downloading ${entry.name}`)
    setMessage(null)
    try {
      const current = await waitForTransfer(
        sessionId,
        await reserveFileDownload(sessionId, entry.path),
      )
      if (current.status !== 'ready') {
        throw new Error(`Download ended with status ${current.status}`)
      }
      const content = await getFileTransferContent(sessionId, current.transfer_id)
      const url = URL.createObjectURL(content)
      const anchor = document.createElement('a')
      anchor.href = url
      anchor.download = entry.name
      anchor.click()
      URL.revokeObjectURL(url)
      setMessage(`Downloaded ${entry.name}`)
    } catch (error) {
      setMessage(errorMessage(error))
    } finally {
      setBusy(null)
    }
  }

  if (!connected) {
    return (
      <section className="card file-transfer-panel">
        <h3 style={{ marginTop: 0 }}>{protocol.toUpperCase()} file browser</h3>
        <p className="muted small">
          Credentials are used only for this reservation-bound connection. TargetHub never exposes the target
          address to the browser.
        </p>
        <form className="file-transfer-connect" onSubmit={(event) => void connect(event)}>
          <label>
            Username
            <input className="input" value={username} onChange={(event) => setUsername(event.target.value)}
              autoComplete="off" required />
          </label>
          {protocol === 'sftp' && (
            <label>
              Authentication
              <select className="input" value={keyMode ? 'key' : 'password'}
                onChange={(event) => { setKeyMode(event.target.value === 'key'); clearSecrets() }}>
                <option value="password">Password</option>
                <option value="key">Private key</option>
              </select>
            </label>
          )}
          {keyMode && protocol === 'sftp' ? (
            <>
              <label className="file-transfer-wide">
                Private key
                <textarea className="input file-transfer-key" value={privateKey}
                  onChange={(event) => setPrivateKey(event.target.value)} required />
              </label>
              <label>
                Passphrase (optional)
                <input className="input" type="password" value={passphrase}
                  onChange={(event) => setPassphrase(event.target.value)} autoComplete="off" />
              </label>
            </>
          ) : (
            <label>
              Password
              <input className="input" type="password" value={password}
                onChange={(event) => setPassword(event.target.value)} autoComplete="off" required />
            </label>
          )}
          <div className="file-transfer-actions">
            <button className="button" type="submit" disabled={busy !== null}>Connect</button>
            {busy && <span className="muted small">{busy}…</span>}
          </div>
        </form>
        {message && <p className="feedback error">{message}</p>}
      </section>
    )
  }

  return (
    <section className="card file-transfer-panel">
      <div className="page-head">
        <div>
          <h3 style={{ margin: 0 }}>{protocol.toUpperCase()} files</h3>
          <p className="muted small">/{path === '/' ? '' : path.slice(1)}</p>
        </div>
        <div className="toolbar">
          <label className="button secondary file-transfer-upload">
            Upload
            <input type="file" onChange={(event) => {
              void upload(event.target.files?.[0])
              event.target.value = ''
            }} disabled={busy !== null} aria-label="Upload file" />
          </label>
          <button className="button ghost" type="button" onClick={() => void refresh()}
            disabled={busy !== null}>Refresh</button>
          <button className="button ghost danger" type="button" onClick={() => void disconnect()}
            disabled={busy !== null}>Disconnect</button>
        </div>
      </div>
      {busy && <p className="feedback info">{busy}…</p>}
      {message && <p className={`feedback ${message.startsWith('Uploaded') || message.startsWith('Downloaded') ? 'success' : 'error'}`}>{message}</p>}
      {truncated && <p className="feedback warning">Listing is truncated at the configured entry limit.</p>}
      <div className="file-transfer-table-wrap">
        <table className="file-transfer-table">
          <thead><tr><th>Name</th><th>Size</th><th>Action</th></tr></thead>
          <tbody>
            {path !== '/' && (
              <tr>
                <td>
                  <button className="text-button" type="button" onClick={() => void refresh(parentPath(path))}
                    disabled={busy !== null}>..</button>
                </td>
                <td>—</td>
                <td><span className="muted small">Parent directory</span></td>
              </tr>
            )}
            {entries.map((entry) => (
              <tr key={entry.path}>
                <td>
                  {entry.kind === 'directory' ? (
                    <button className="text-button" type="button" onClick={() => void refresh(entry.path)}
                      disabled={busy !== null}>{entry.name}/</button>
                  ) : entry.name}
                </td>
                <td>{fileSize(entry.size_bytes)}</td>
                <td>
                  {entry.kind === 'file' && (
                    <button className="button ghost" type="button" onClick={() => void download(entry)}
                      disabled={busy !== null}>Download</button>
                  )}
                </td>
              </tr>
            ))}
            {entries.length === 0 && (
              <tr><td colSpan={3} className="muted">Directory is empty.</td></tr>
            )}
          </tbody>
        </table>
      </div>
    </section>
  )
}
