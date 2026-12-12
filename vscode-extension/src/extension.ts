import { createServer, type Socket } from 'node:net'
import { type RawData } from 'ws'
import * as vscode from 'vscode'

import { HubClient, HubError, type Session } from './client'

const TOKEN_KEY = 'targethub.token'
const TOKEN_ID_KEY = 'targethub.tokenId'
const DURATIONS = ['30', '60', '120', '240']

async function client(context: vscode.ExtensionContext): Promise<HubClient> {
  const url = vscode.workspace.getConfiguration('targethub').get<string>('url', 'http://127.0.0.1:28765')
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
    const url = vscode.workspace.getConfiguration('targethub').get<string>('url', 'http://127.0.0.1:28765')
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

  register('targethub.reserveTag', async () => {
    const hub = await client(context)
    const tags = [...new Set((await hub.listTargets()).flatMap((t) => t.tags ?? []))].sort()
    const tag = await pick(tags.map((label) => ({ label })), 'Reserve any free target with tag')
    if (!tag) return
    const minutes = await askMinutes()
    if (!minutes) return
    const reservation = await hub.reserveAny(tag.label, minutes)
    const target = (await hub.listTargets()).find((t) => t.id === reservation.target_id)
    void vscode.window.showInformationMessage(`TargetHub: reserved ${target?.name ?? reservation.target_id} for ${minutes} minutes`)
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
        { label: 'Join by tag' },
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
          label: entry.target_id ?? entry.tag ?? entry.id,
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
    if (action.label === 'Join by tag') {
      const tag = await pick((await hub.listTags()).map((label) => ({ label })), 'Tag to wait for')
      if (!tag) return
      await hub.joinWaitlist(undefined, tag.label, minutes)
    } else {
      const target = await pick(
        (await hub.listTargets()).map((item) => ({ label: item.name, id: item.id })),
        'Target to wait for',
      )
      if (!target) return
      await hub.joinWaitlist(target.id, undefined, minutes)
    }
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

  let tunnel: ActiveTunnel | undefined
  register('targethub.tunnel', async () => {
    if (tunnel) {
      const stop = await vscode.window.showWarningMessage(
        `TargetHub: tunnel is already listening on 127.0.0.1:${tunnel.port}`,
        { modal: true },
        'Stop existing tunnel',
      )
      if (stop) {
        tunnel.dispose()
        tunnel = undefined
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
    tunnel = await startTunnel(hub, session.id, portText ? Number.parseInt(portText, 10) : 0, output)
    context.subscriptions.push({
      dispose: () => {
        tunnel?.dispose()
        tunnel = undefined
      },
    })
    output.appendLine(`[targethub] listening on 127.0.0.1:${tunnel.port}`)
    output.show(true)
    void vscode.window.showInformationMessage(`TargetHub: tunnel ready on 127.0.0.1:${tunnel.port}`)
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

export function deactivate(): void {}
