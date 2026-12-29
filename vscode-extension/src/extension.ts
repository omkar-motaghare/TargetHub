import { createHash } from 'node:crypto'
import { basename, dirname } from 'node:path'
import { mkdir, readFile, writeFile } from 'node:fs/promises'
import { createServer, type Socket } from 'node:net'
import { type RawData } from 'ws'
import * as vscode from 'vscode'

import { HubClient, HubError, type Session } from './client'

const TOKEN_KEY = 'targethub.token'
const TOKEN_ID_KEY = 'targethub.tokenId'
const DURATIONS = ['30', '60', '120', '240']
const FILE_TRANSFER_TERMINAL = new Set(['completed', 'failed', 'cancelled', 'expired', 'ready'])

type FileProtocol = 'ftp' | 'sftp'
type ActiveDebugSession = { tunnel: ActiveTunnel; hub: HubClient; sessionId: string }

let activeTunnel: ActiveTunnel | undefined
const activeDebug = new Map<string, ActiveDebugSession>()

async function client(context: vscode.ExtensionContext): Promise<HubClient> {
  const url = vscode.workspace.getConfiguration('targethub').get<string>('url', 'http://127.0.0.1:5051')
  const token = await context.secrets.get(TOKEN_KEY)
  return new HubClient(url, token)
}

async function guarded(action: () => Promise<void>): Promise<void> {
  try {
    await action()
  } catch (error) {
    const message = error instanceof HubError ? error.message : String(error)
    void vscode.window.showErrorMessage(`TargetHub: ${message}`)
  }
}

async function pick<T extends vscode.QuickPickItem>(items: T[], placeHolder: string): Promise<T | undefined> {
  if (items.length === 0) {
    void vscode.window.showInformationMessage(`TargetHub: nothing to choose (${placeHolder})`)
    return undefined
  }
  return vscode.window.showQuickPick(items, { placeHolder })
}

async function askMinutes(): Promise<number | undefined> {
  const choice = await vscode.window.showQuickPick(DURATIONS.map((value) => `${value} minutes`), { placeHolder: 'Duration' })
  return choice ? Number.parseInt(choice, 10) : undefined
}

async function waitFileTransfer(
  hub: HubClient,
  sessionId: string,
  transferId: string,
): Promise<{ transfer_id: string; status: string }> {
  let current = await hub.getFileTransfer(sessionId, transferId)
  while (!FILE_TRANSFER_TERMINAL.has(current.status)) {
    await new Promise((resolve) => setTimeout(resolve, 1000))
    current = await hub.getFileTransfer(sessionId, transferId)
  }
  return current
}

function checksum(data: Uint8Array): string {
  return createHash('sha256').update(data).digest('hex')
}

async function workspaceFolder(): Promise<vscode.WorkspaceFolder> {
  const folders = vscode.workspace.workspaceFolders ?? []
  if (folders.length === 0) {
    throw new Error('Open a workspace folder first')
  }
  if (folders.length === 1) return folders[0]
  const chosen = await pick(
    folders.map((folder) => ({ label: folder.name, folder })),
    'Select workspace folder',
  )
  if (!chosen) throw new Error('Workspace folder selection cancelled')
  return chosen.folder
}

async function loadLaunchJson(path: string): Promise<Record<string, unknown>> {
  try {
    const raw = await readFile(path, 'utf-8')
    const parsed = JSON.parse(raw)
    if (typeof parsed === 'object' && parsed !== null) return parsed as Record<string, unknown>
    throw new Error('Malformed launch.json: expected a JSON object at root')
  } catch (error) {
    if (typeof error === 'object' && error !== null && 'code' in error && (error as { code?: string }).code === 'ENOENT') {
      return { version: '0.2.0', configurations: [] }
    }
    if (error instanceof SyntaxError) {
      throw new Error('Malformed launch.json: fix JSON syntax manually before starting debugger')
    }
    throw error
  }
}

async function closeActiveDebugSession(name: string): Promise<void> {
  const active = activeDebug.get(name)
  if (!active) return
  activeDebug.delete(name)
  active.tunnel.dispose()
  try {
    await active.hub.closeSession(active.sessionId)
  } catch {
    // best-effort cleanup during teardown
  }
}

async function closeAllDebugSessions(): Promise<void> {
  const names = [...activeDebug.keys()]
  for (const name of names) await closeActiveDebugSession(name)
}

function cortexDebugAvailable(): boolean {
  return Boolean(vscode.extensions.getExtension('marus25.cortex-debug'))
}

export async function signOut(context: vscode.ExtensionContext, hub: HubClient): Promise<void> {
  let failure: unknown
  let tokenId: string | undefined
  let token: string | undefined
  try {
    ;[tokenId, token] = await Promise.all([
      context.secrets.get(TOKEN_ID_KEY),
      context.secrets.get(TOKEN_KEY),
    ])
  } catch (error) {
    failure = error
  }
  try {
    if (tokenId) await hub.revokeApiToken(tokenId)
    else if (token) await hub.revokeLegacyVscodeToken(token)
  } catch (error) {
    failure ??= error
  }
  const cleared = await Promise.allSettled([
    context.secrets.delete(TOKEN_KEY),
    context.secrets.delete(TOKEN_ID_KEY),
  ])
  for (const result of cleared) {
    if (result.status === 'rejected' && failure === undefined) failure = result.reason
  }
  if (failure !== undefined) throw failure
}

/** Raw-keystroke console with WebSocket transport and a long-read REST fallback. */
export function serialTerminal(hub: HubClient, sessionId: string, name: string): vscode.Pseudoterminal {
  const output = new vscode.EventEmitter<string>()
  let running = false
  let socket: ReturnType<HubClient['serialWebSocket']> | undefined
  let socketReady = false
  let restRunning = false
  let fallbackTimer: NodeJS.Timeout | undefined

  const message = (error: unknown) => (error instanceof HubError ? error.message : String(error))
  const fallback = () => {
    if (!running || restRunning) return
    restRunning = true
    if (socket) {
      const closing = socket
      socket = undefined
      closing.close()
    }
    void (async () => {
      while (running && !socket) {
        try {
          const text = await hub.serialRead(sessionId)
          if (text) output.fire(text)
        } catch (error) {
          output.fire(`\r\n[${name}] ${message(error)}\r\n`)
          if (error instanceof HubError && error.status === 409) {
            running = false
            return
          }
          await new Promise((resolve) => setTimeout(resolve, 2000))
        }
      }
    })()
  }

  const pump = async () => {
    try {
      const connection = hub.serialWebSocket(sessionId)
      socket = connection
      fallbackTimer = setTimeout(fallback, 5000)
      connection.on('message', (raw: RawData) => {
        try {
          const event = JSON.parse(raw.toString()) as { type: string; data?: string; message?: string; reason?: string }
          if (event.type === 'ready') {
            socketReady = true
            if (fallbackTimer) clearTimeout(fallbackTimer)
            restRunning = false
            return
          }
          if (event.type === 'output') output.fire(event.data ?? '')
          if (event.type === 'notice') output.fire(`\r\n[${name}] ${event.message ?? 'notice'}\r\n`)
          if (event.type === 'closed') {
            output.fire(`\r\n[${name}] ${event.reason ?? 'closed'}\r\n`)
            running = false
          }
        } catch {
          output.fire(`\r\n[${name}] invalid console message\r\n`)
        }
      })
      connection.on('error', () => fallback())
      connection.on('close', () => {
        if (running) fallback()
      })
    } catch (error) {
      output.fire(`\r\n[${name}] WebSocket unavailable: ${message(error)}; using REST\r\n`)
      fallback()
    }
  }

  const write = (data: string) => {
    if (socket && socketReady) {
      try {
        socket.send(JSON.stringify({ type: 'input', data }))
        return
      } catch {
        socketReady = false
        fallback()
      }
    }
    hub.serialWrite(sessionId, data).catch((error: unknown) => output.fire(`\r\n[${name}] write failed: ${message(error)}\r\n`))
  }

  return {
    onDidWrite: output.event,
    open: () => {
      void hub.execute(sessionId, 'open').then(
        () => {
          running = true
          void pump()
        },
        (error: unknown) => output.fire(`[${name}] open failed: ${String(error)}\r\n`),
      )
    },
    close: () => {
      running = false
      if (fallbackTimer) clearTimeout(fallbackTimer)
      socket?.close()
      output.dispose()
    },
    handleInput: (data: string) => {
      write(data)
    },
  }
}

type ActiveTunnel = vscode.Disposable & { port: number }

export function startTunnel(
  hub: HubClient,
  sessionId: string,
  localPort: number,
  output: vscode.OutputChannel,
): Promise<ActiveTunnel> {
  return new Promise((resolve, reject) => {
    const connections = new Set<{ local: Socket; remote: ReturnType<HubClient['tunnelWebSocket']> }>()
    let active = false
    const server = createServer((local) => {
      if (active) {
        output.appendLine('[targethub] only one local connection is allowed per tunnel session')
        local.end()
        return
      }
      active = true
      local.pause()
      let remote: ReturnType<HubClient['tunnelWebSocket']>
      try {
        remote = hub.tunnelWebSocket(sessionId)
      } catch (error) {
        active = false
        output.appendLine(`[targethub] cannot open tunnel: ${error instanceof Error ? error.message : String(error)}`)
        local.end()
        return
      }
      const pending: Buffer[] = []
      let ready = false
      let sending = false
      const pair = { local, remote }
      connections.add(pair)

      const close = () => {
        active = false
        connections.delete(pair)
      }
      const flush = () => {
        if (!ready || sending || pending.length === 0 || local.destroyed) {
          if (ready && !sending && pending.length === 0 && !local.readableEnded) local.resume()
          return
        }
        sending = true
        local.pause()
        remote.send(pending.shift()!, (error) => {
          sending = false
          if (error) {
            output.appendLine(`[targethub] tunnel send failed: ${error.message}`)
            local.end()
            return
          }
          flush()
        })
      }
      local.on('data', (data: Buffer) => {
        pending.push(data)
        flush()
      })
      local.on('close', () => {
        remote.close()
        close()
      })
      remote.on('message', (raw: RawData, isBinary: boolean) => {
        if (isBinary) {
          const data = Buffer.isBuffer(raw) ? raw : Buffer.from(raw as ArrayBuffer)
          if (!local.write(data)) {
            remote.pause()
            local.once('drain', () => remote.resume())
          }
          return
        }
        let event: { type: string; message?: string; reason?: string }
        try {
          event = JSON.parse(raw.toString())
        } catch {
          output.appendLine('[targethub] invalid tunnel message')
          local.end()
          return
        }
        if (event.type === 'ready') {
          ready = true
          flush()
        } else if (event.type === 'closed') {
          output.appendLine(`[targethub] ${event.reason ?? 'remote connection closed'}`)
          local.end()
        } else if (event.type === 'notice') {
          output.appendLine(`[targethub] ${event.message ?? 'notice'}`)
        }
      })
      remote.on('error', (error) => {
        output.appendLine(`[targethub] tunnel error: ${error.message}`)
        local.end()
      })
      remote.on('close', () => local.end())
    })
    server.once('error', reject)
    server.listen(localPort, '127.0.0.1', () => {
      const address = server.address()
      if (!address || typeof address === 'string') {
        reject(new Error('Could not determine tunnel port'))
        return
      }
      resolve({
        port: address.port,
        dispose: () => {
          for (const connection of connections) {
            connection.local.destroy()
            connection.remote.close()
          }
          connections.clear()
          active = false
          server.close()
        },
      })
    })
  })
}

export function activate(context: vscode.ExtensionContext): void {
  const output = vscode.window.createOutputChannel('TargetHub')
  context.subscriptions.push(output)
  const register = (command: string, handler: () => Promise<void>) =>
    context.subscriptions.push(vscode.commands.registerCommand(command, () => guarded(handler)))
  const showJson = (label: string, value: unknown) => {
    output.appendLine(`\n[${label}]\n${JSON.stringify(value, null, 2)}`)
    output.show(true)
  }

  register('targethub.login', async () => {
    const username = await vscode.window.showInputBox({ prompt: 'TargetHub username' })
    const password = username ? await vscode.window.showInputBox({ prompt: 'Password', password: true }) : undefined
    if (!username || !password) return
    const hub = await client(context)
    const token = await hub.login(username, password, `vscode@${vscode.env.machineId.slice(0, 8)}`)
    await context.secrets.store(TOKEN_KEY, token)
    const tokenId = hub.tokenId()
    if (tokenId) await context.secrets.store(TOKEN_ID_KEY, tokenId)
    void vscode.window.showInformationMessage(`TargetHub: signed in as ${username}`)
  })

  register('targethub.useToken', async () => {
    const token = await vscode.window.showInputBox({ prompt: 'Personal API token (Account → API tokens)', password: true })
    if (!token) return
    const url = vscode.workspace.getConfiguration('targethub').get<string>('url', 'http://127.0.0.1:5051')
    const candidate = new HubClient(url, token.trim())
    const username = await candidate.username()
    await context.secrets.store(TOKEN_KEY, token.trim())
    await context.secrets.delete(TOKEN_ID_KEY)
    void vscode.window.showInformationMessage(`TargetHub: signed in as ${username}`)
  })

  register('targethub.logout', async () => {
    await signOut(context, await client(context))
    void vscode.window.showInformationMessage('TargetHub: signed out')
  })

  register('targethub.reserve', async () => {
    const hub = await client(context)
    const targets = (await hub.listTargets()).filter((t) => t.enabled)
    const chosen = await pick(
      targets.map((t) => ({
        label: t.name,
        description: t.availability?.state ?? '',
        detail: t.availability?.reserved_by ? `reserved by ${t.availability.reserved_by}` : undefined,
        id: t.id,
      })),
      'Target to reserve',
    )
    if (!chosen) return
    const minutes = await askMinutes()
    if (!minutes) return
    await hub.reserve(chosen.id, minutes)
    void vscode.window.showInformationMessage(`TargetHub: reserved ${chosen.label} for ${minutes} minutes`)
  })

  const pickReservation = async (hub: HubClient, placeHolder: string) => {
    const names = Object.fromEntries((await hub.listTargets()).map((t) => [t.id, t.name]))
    return pick(
      (await hub.myReservations()).map((r) => ({
        label: names[r.target_id] ?? r.target_id,
        description: r.ends_at ? `until ${new Date(r.ends_at).toLocaleTimeString()}` : '',
        id: r.id,
      })),
      placeHolder,
    )
  }

  register('targethub.extend', async () => {
    const hub = await client(context)
    const chosen = await pickReservation(hub, 'Reservation to extend')
    if (!chosen) return
    const minutes = await askMinutes()
    if (!minutes) return
    const updated = await hub.extend(chosen.id, minutes)
    void vscode.window.showInformationMessage(
      `TargetHub: ${chosen.label} extended until ${updated.ends_at ? new Date(updated.ends_at).toLocaleTimeString() : '?'}`,
    )
  })

  register('targethub.release', async () => {
    const hub = await client(context)
    const chosen = await pickReservation(hub, 'Reservation to release')
    if (chosen) {
      await hub.release(chosen.id)
      void vscode.window.showInformationMessage(`TargetHub: released ${chosen.label}`)
    }
  })

  register('targethub.waitlist', async () => {
    const hub = await client(context)
    const action = await pick(
      [
        { label: 'View waitlist' },
        { label: 'Join for a target' },
        { label: 'Leave waitlist' },
      ],
      'Waitlist action',
    )
    if (!action) return
    if (action.label === 'View waitlist') {
      showJson('Waitlist', await hub.listWaitlist())
      return
    }
    if (action.label === 'Leave waitlist') {
      const entries = await pick(
        (await hub.listWaitlist()).map((entry) => ({
          label: entry.target_id,
          description: `${entry.status}${entry.position ? ` · position ${entry.position}` : ''}`,
          id: entry.id,
        })),
        'Waitlist entry to leave',
      )
      if (entries) {
        await hub.leaveWaitlist(entries.id)
        void vscode.window.showInformationMessage('TargetHub: left waitlist')
      }
      return
    }
    const minutes = await askMinutes()
    if (!minutes) return
    const target = await pick(
      (await hub.listTargets()).map((item) => ({ label: item.name, id: item.id })),
      'Target to wait for',
    )
    if (!target) return
    await hub.joinWaitlist(target.id, minutes)
    void vscode.window.showInformationMessage(`TargetHub: joined waitlist for ${minutes} minutes`)
  })

  register('targethub.sessions', async () => {
    const hub = await client(context)
    const sessions = await hub.listSessions()
    const targets = Object.fromEntries((await hub.listTargets()).map((target) => [target.id, target.name]))
    showJson(
      'Sessions',
      sessions.map((session) => ({ ...session, target: targets[session.target_id] ?? session.target_id })),
    )
  })

  register('targethub.closeSession', async () => {
    const hub = await client(context)
    const chosen = await pickSession(await hub.activeSessions(), 'Session to close')
    if (!chosen) return
    await hub.closeSession(chosen.id)
    void vscode.window.showInformationMessage(`TargetHub: closed ${chosen.label}`)
  })

  const sessionFor = async (hub: HubClient, capability: string) => {
    const names = Object.fromEntries((await hub.listTargets()).map((t) => [t.id, t.name]))
    const existing = await hub.activeSessions(capability)
    if (existing.length) {
      return pick(existing.map((s) => ({ label: names[s.target_id] ?? s.target_id, id: s.id })), `${capability} session`)
    }
    const reservation = await pickReservation(hub, `Reservation to open a ${capability} session on`)
    if (!reservation) return undefined
    const session = await hub.openSession(reservation.id, capability)
    return { label: reservation.label, id: session.id }
  }

  register('targethub.power', async () => {
    const hub = await client(context)
    const session = await sessionFor(hub, 'power')
    if (!session) return
    const operation = await vscode.window.showQuickPick(['on', 'off', 'status', 'cycle', 'reset'], { placeHolder: 'Operation' })
    if (!operation) return
    const result = await vscode.window.withProgress(
      { location: vscode.ProgressLocation.Notification, title: `TargetHub: power ${operation}…` },
      () => hub.execute(session.id, operation),
    )
    void vscode.window.showInformationMessage(`TargetHub: ${session.label}: ${result.message}`)
  })

  register('targethub.serial', async () => {
    const hub = await client(context)
    const session = await sessionFor(hub, 'serial')
    if (!session) return
    const name = `TargetHub ${session.label}`
    vscode.window.createTerminal({ name, pty: serialTerminal(hub, session.id, name) }).show()
  })

  activeTunnel = undefined
  register('targethub.tunnel', async () => {
    if (activeTunnel) {
      const stop = await vscode.window.showWarningMessage(
        `TargetHub: tunnel is already listening on 127.0.0.1:${activeTunnel.port}`,
        { modal: true },
        'Stop existing tunnel',
      )
      if (stop) {
        activeTunnel.dispose()
        activeTunnel = undefined
      }
      return
    }
    const hub = await client(context)
    const session = await sessionFor(hub, 'tunnel')
    if (!session) return
    const portText = await vscode.window.showInputBox({
      prompt: 'Local port (leave empty to choose automatically)',
      validateInput: (value) => (!value || /^\d+$/.test(value) ? undefined : 'Enter a valid port'),
    })
    if (portText === undefined) return
    activeTunnel = await startTunnel(hub, session.id, portText ? Number.parseInt(portText, 10) : 0, output)
    context.subscriptions.push({
      dispose: () => {
        activeTunnel?.dispose()
        activeTunnel = undefined
      },
    })
    output.appendLine(`[targethub] listening on 127.0.0.1:${activeTunnel.port}`)
    output.show(true)
    void vscode.window.showInformationMessage(`TargetHub: tunnel ready on 127.0.0.1:${activeTunnel.port}`)
  })

  register('targethub.deploy', async () => {
    const hub = await client(context)
    const session = await sessionFor(hub, 'deploy')
    if (!session) return
    const source = await pick(
      [{ label: 'Uploaded artifact' }, { label: 'URL and SHA-256' }],
      'Deployment source',
    )
    if (!source) return
    let params: { artifact_id?: string; url?: string; sha256?: string }
    if (source.label === 'Uploaded artifact') {
      const artifact = await pick(
        (await hub.listArtifacts()).map((item) => ({
          label: item.name,
          description: `${item.size_bytes} bytes`,
          detail: item.description,
          id: item.id,
        })),
        'Artifact to deploy',
      )
      if (!artifact) return
      params = { artifact_id: artifact.id }
    } else {
      const url = await vscode.window.showInputBox({ prompt: 'Firmware URL' })
      const sha256 = url ? await vscode.window.showInputBox({ prompt: 'SHA-256 checksum' }) : undefined
      if (!url || !sha256) return
      params = { url, sha256 }
    }
    const result = await vscode.window.withProgress(
      { location: vscode.ProgressLocation.Notification, title: `TargetHub: deploying to ${session.label}…` },
      () => hub.deploy(session.id, params),
    )
    void vscode.window.showInformationMessage(`TargetHub: ${result.message}`)
  })

  register('targethub.artifacts', async () => {
    const hub = await client(context)
    const action = await pick(
      [{ label: 'List artifacts' }, { label: 'Upload artifact' }, { label: 'Delete artifact' }],
      'Artifact action',
    )
    if (!action) return
    if (action.label === 'List artifacts') {
      showJson('Artifacts', await hub.listArtifacts())
      return
    }
    if (action.label === 'Upload artifact') {
      const chosen = await vscode.window.showOpenDialog({ canSelectMany: false, title: 'Select firmware artifact' })
      if (!chosen?.[0]) return
      const description = await vscode.window.showInputBox({ prompt: 'Description (optional)' })
      if (description === undefined) return
      showJson('Uploaded artifact', await hub.uploadArtifact(chosen[0].fsPath, description))
      return
    }
    const artifact = await pick(
      (await hub.listArtifacts()).map((item) => ({ label: item.name, detail: item.description, id: item.id })),
      'Artifact to delete',
    )
    if (artifact) {
      await hub.deleteArtifact(artifact.id)
      void vscode.window.showInformationMessage(`TargetHub: deleted ${artifact.label}`)
    }
  })

  register('targethub.searchTranscripts', async () => {
    const hub = await client(context)
    const text = await vscode.window.showInputBox({ prompt: 'Transcript text (at least 2 characters)' })
    if (!text || text.trim().length < 2) return
    const result = await hub.searchTranscripts(text.trim())
    output.appendLine(`\n[Transcript matches: ${text.trim()}]`)
    result.hits.forEach((hit) =>
      output.appendLine(`${hit.started_at} ${hit.target} ${hit.session_id.slice(0, 8)}:${hit.line}: ${hit.text}`),
    )
    if (result.truncated) output.appendLine('(more results exist)')
    output.show(true)
  })

  register('targethub.teams', async () => {
    const hub = await client(context)
    const teams = await hub.myTeams()
    const chosen = await pick(teams.map((label) => ({ label })), 'Your teams')
    if (chosen) void vscode.window.showInformationMessage(`TargetHub: ${chosen.label}`)
  })

  register('targethub.report', async () => {
    const hub = await client(context)
    const days = await vscode.window.showInputBox({ prompt: 'Report period in days', value: '30' })
    if (!days || !/^\d+$/.test(days)) return
    showJson('Usage report', await hub.usageReport(Number.parseInt(days, 10)))
  })

  register('targethub.files', async () => {
    const hub = await client(context)
    const action = await pick(
      [
        { label: 'Open file session' },
        { label: 'List files' },
        { label: 'Upload file' },
        { label: 'Download file' },
        { label: 'Close file session' },
      ],
      'File transfer action',
    )
    if (!action) return

    const selectFileSession = async (): Promise<{ id: string; label: string } | undefined> => {
      const current = await hub.activeSessions()
      const fileSessions = current.filter((session) => session.capability_type === 'ftp' || session.capability_type === 'sftp')
      if (fileSessions.length) {
        return pick(
          fileSessions.map((session) => ({
            id: session.id,
            label: `${session.capability_type}: ${session.target_id}`,
          })),
          'File session',
        )
      }
      const reservation = await pickReservation(hub, 'Reservation to open a file session on')
      if (!reservation) return undefined
      const protocol = await pick(
        [
          { label: 'SFTP', value: 'sftp' as FileProtocol },
          { label: 'FTP', value: 'ftp' as FileProtocol },
        ],
        'File protocol',
      )
      if (!protocol) return undefined
      const opened = await hub.openSession(reservation.id, protocol.value)
      return { id: opened.id, label: `${protocol.value}: ${reservation.label}` }
    }

    if (action.label === 'Open file session') {
      const session = await selectFileSession()
      if (!session) return
      const username = await vscode.window.showInputBox({ prompt: 'Remote username' })
      if (!username) return
      const auth = await pick(
        [{ label: 'Password' }, { label: 'Private key (SFTP)' }],
        'Authentication mode',
      )
      if (!auth) return
      if (auth.label.startsWith('Password')) {
        const password = await vscode.window.showInputBox({ prompt: 'Password', password: true })
        if (!password) return
        await hub.openFileSession(session.id, { username, password })
      } else {
        const keyPath = await vscode.window.showOpenDialog({ canSelectMany: false, title: 'Select private key file' })
        if (!keyPath?.[0]) return
        const privateKey = await readFile(keyPath[0].fsPath, 'utf-8')
        const passphrase = await vscode.window.showInputBox({ prompt: 'Passphrase (optional)', password: true })
        await hub.openFileSession(session.id, {
          username,
          private_key: privateKey,
          ...(passphrase ? { passphrase } : {}),
        })
      }
      void vscode.window.showInformationMessage(`TargetHub: file session opened for ${session.label}`)
      return
    }

    const session = await selectFileSession()
    if (!session) return

    if (action.label === 'List files') {
      const path = await vscode.window.showInputBox({ prompt: 'Remote path', value: '/' })
      if (!path) return
      showJson(`Files ${session.label}`, await hub.listSessionFiles(session.id, path))
      return
    }

    if (action.label === 'Upload file') {
      const local = await vscode.window.showOpenDialog({ canSelectMany: false, title: 'Select local file' })
      if (!local?.[0]) return
      const remote = await vscode.window.showInputBox({
        prompt: 'Remote destination path',
        value: `/${basename(local[0].fsPath)}`,
      })
      if (!remote) return
      const payload = await readFile(local[0].fsPath)
      const transfer = await hub.reserveFileUpload(session.id, remote, payload.byteLength, checksum(payload))
      await hub.uploadFileContent(session.id, transfer.transfer_id, payload)
      const done = await waitFileTransfer(hub, session.id, transfer.transfer_id)
      if (done.status !== 'completed') throw new Error(`Upload finished with status ${done.status}`)
      void vscode.window.showInformationMessage(`TargetHub: uploaded ${basename(local[0].fsPath)}`)
      return
    }

    if (action.label === 'Download file') {
      const remote = await vscode.window.showInputBox({ prompt: 'Remote file path', value: '/' })
      if (!remote) return
      const target = await vscode.window.showSaveDialog({ title: 'Save downloaded file as' })
      if (!target) return
      const transfer = await hub.reserveFileDownload(session.id, remote)
      const done = await waitFileTransfer(hub, session.id, transfer.transfer_id)
      if (done.status !== 'ready') throw new Error(`Download finished with status ${done.status}`)
      const content = await hub.getFileTransferContent(session.id, transfer.transfer_id)
      await mkdir(dirname(target.fsPath), { recursive: true })
      await writeFile(target.fsPath, content)
      void vscode.window.showInformationMessage(`TargetHub: downloaded to ${target.fsPath}`)
      return
    }

    await hub.closeFileSession(session.id)
    void vscode.window.showInformationMessage(`TargetHub: file session closed for ${session.label}`)
  })

  context.subscriptions.push(
    vscode.debug.onDidTerminateDebugSession((ended) => {
      void closeActiveDebugSession(ended.name)
    }),
  )

  register('targethub.debugger', async () => {
    const hub = await client(context)
    if (!cortexDebugAvailable()) {
      throw new Error('Cortex-Debug extension (marus25.cortex-debug) is required but not installed')
    }
    const reservation = await pickReservation(hub, 'Reservation for debugger session')
    if (!reservation) return

    const deployChoice = await pick(
      [
        { label: 'Skip deploy' },
        { label: 'Deploy from artifact' },
        { label: 'Deploy from URL + SHA256' },
      ],
      'Deploy before debugging?',
    )
    if (!deployChoice) return
    if (deployChoice.label === 'Deploy from artifact') {
      const artifact = await pick(
        (await hub.listArtifacts()).map((item) => ({
          label: item.name,
          description: `${item.size_bytes} bytes`,
          detail: item.description,
          id: item.id,
        })),
        'Artifact to deploy',
      )
      if (!artifact) return
      const deploySession = await hub.openSession(reservation.id, 'deploy')
      await hub.deploy(deploySession.id, { artifact_id: artifact.id })
      await hub.closeSession(deploySession.id)
    } else if (deployChoice.label === 'Deploy from URL + SHA256') {
      const url = await vscode.window.showInputBox({ prompt: 'Firmware URL' })
      if (!url) return
      const sha256 = await vscode.window.showInputBox({ prompt: 'SHA-256 checksum' })
      if (!sha256) return
      const deploySession = await hub.openSession(reservation.id, 'deploy')
      await hub.deploy(deploySession.id, { url, sha256 })
      await hub.closeSession(deploySession.id)
    }

    const executable = await vscode.window.showInputBox({
      prompt: 'Path to local ELF executable for Cortex-Debug',
      value: '${workspaceFolder}/build/firmware.elf',
    })
    if (!executable) return

    const gdbSession = await hub.openSession(reservation.id, 'gdb')
    let tunnel: ActiveTunnel | undefined
    try {
      tunnel = await startTunnel(hub, gdbSession.id, 0, output)
      const folder = await workspaceFolder()
      const vscodeDir = `${folder.uri.fsPath}/.vscode`
      const launchPath = `${vscodeDir}/launch.json`
      await mkdir(vscodeDir, { recursive: true })
      const launch = await loadLaunchJson(launchPath)
      const configurations = Array.isArray(launch.configurations) ? [...launch.configurations] : []
      const name = `TargetHub Debug ${reservation.label}`
      const config = {
        name,
        type: 'cortex-debug',
        request: 'launch',
        servertype: 'external',
        gdbTarget: `127.0.0.1:${tunnel.port}`,
        cwd: '${workspaceFolder}',
        executable,
        runToEntryPoint: 'main',
      }
      const index = configurations.findIndex((item) => typeof item === 'object' && item !== null && (item as { name?: string }).name === name)
      if (index >= 0) configurations[index] = config
      else configurations.push(config)
      launch.configurations = configurations
      await writeFile(launchPath, `${JSON.stringify(launch, null, 2)}\n`, 'utf-8')

      activeDebug.set(name, { tunnel, hub, sessionId: gdbSession.id })
      const started = await vscode.debug.startDebugging(folder, name)
      if (!started) {
        await closeActiveDebugSession(name)
        throw new Error('VS Code failed to start Cortex-Debug')
      }
      void vscode.window.showInformationMessage(`TargetHub: debugger ready on 127.0.0.1:${tunnel.port}`)
    } catch (error) {
      if (tunnel) tunnel.dispose()
      await hub.closeSession(gdbSession.id).catch(() => undefined)
      throw error
    }
  })

  context.subscriptions.push({
    dispose: () => {
      void closeAllDebugSessions()
      if (activeTunnel) {
        activeTunnel.dispose()
        activeTunnel = undefined
      }
    },
  })
}

async function pickSession(sessions: Session[], placeHolder: string) {
  return pick(
    sessions.map((session) => ({
      label: `${session.capability_type}: ${session.target_id}`,
      description: session.id.slice(0, 8),
      id: session.id,
    })),
    placeHolder,
  )
}

export async function deactivate(): Promise<void> {
  await closeAllDebugSessions()
  if (activeTunnel) {
    activeTunnel.dispose()
    activeTunnel = undefined
  }
}
