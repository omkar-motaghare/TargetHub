import { readFile } from 'node:fs/promises'
import { basename } from 'node:path'
import WebSocket from 'ws'

export class HubError extends Error {
  constructor(
    readonly status: number,
    message: string,
  ) {
    super(message)
  }
}

export type Availability = { state: string; reserved_by: string | null; reserved_until: string | null }
export type Target = { id: string; name: string; enabled: boolean; availability?: Availability | null }
export type Reservation = { id: string; target_id: string; user_id: string; status: string; starts_at?: string; ends_at?: string }
export type Session = { id: string; target_id: string; capability_type: string; status: string; reservation_id?: string }
export type WaitlistEntry = {
  id: string
  target_id: string
  status: string
  position?: number
  reservation_id?: string
}
export type FileTransferProtocol = 'ftp' | 'sftp'
export type FileEntry = {
  name: string
  path: string
  kind: 'file' | 'directory'
  size_bytes: number | null
  modified_at: string | null
}
export type FileTransfer = {
  transfer_id: string
  direction: 'upload' | 'download'
  path: string
  name: string
  size_bytes: number | null
  sha256: string | null
  status: string
  created_at: string
  completed_at: string | null
}
export type Artifact = { id: string; name: string; description?: string; size_bytes: number; sha256: string }
export type Team = { id: string; name: string; description?: string; members: string[]; target_ids: string[] }
export type TranscriptHit = {
  session_id: string
  target: string
  user_id: string
  started_at: string
  line: number
  text: string
}
export type Fetch = typeof fetch
type Socket = Pick<WebSocket, 'on' | 'once' | 'send' | 'close' | 'readyState' | 'pause' | 'resume'>
export type WebSocketFactory = (url: string) => Socket

async function detail(response: Response): Promise<string> {
  const text = await response.text()
  try {
    const body = JSON.parse(text) as { detail?: unknown }
    return typeof body.detail === 'string' ? body.detail : text
  } catch {
    return text || response.statusText
  }
}

export class HubClient {
  private user: string | undefined
  private apiTokenId: string | undefined

  constructor(
    private readonly baseUrl: string,
    private token: string | undefined,
    private readonly doFetch: Fetch = fetch,
    private readonly socketFactory: WebSocketFactory = (url) => new WebSocket(url),
  ) {}

  private async request<T>(
    method: string,
    path: string,
    body?: unknown,
    form?: URLSearchParams,
    upload?: FormData,
  ): Promise<T> {
    const headers: Record<string, string> = {}
    if (this.token) headers.Authorization = `Bearer ${this.token}`
    if (body !== undefined) headers['Content-Type'] = 'application/json'
    let response: Response
    try {
      response = await this.doFetch(`${this.baseUrl.replace(/\/$/, '')}/api/v1${path}`, {
        method,
        headers,
        body: upload ?? form ?? (body === undefined ? undefined : JSON.stringify(body)),
      })
    } catch (error) {
      throw new HubError(0, `Cannot reach TargetHub: ${error instanceof Error ? error.message : String(error)}`)
    }
    if (!response.ok) throw new HubError(response.status, await detail(response))
    const text = await response.text()
    return (text ? JSON.parse(text) : undefined) as T
  }

  private async requestBytes(method: string, path: string): Promise<Uint8Array> {
    const headers: Record<string, string> = {}
    if (this.token) headers.Authorization = `Bearer ${this.token}`
    let response: Response
    try {
      response = await this.doFetch(`${this.baseUrl.replace(/\/$/, '')}/api/v1${path}`, {
        method,
        headers,
      })
    } catch (error) {
      throw new HubError(0, `Cannot reach TargetHub: ${error instanceof Error ? error.message : String(error)}`)
    }
    if (!response.ok) throw new HubError(response.status, await detail(response))
    return new Uint8Array(await response.arrayBuffer())
  }

  /**
   * Password sign-in that returns a long-lived personal API token (named after this machine),
   * so the extension keeps working after the 15-minute access token expires.
   */
  async login(username: string, password: string, tokenName = 'vscode'): Promise<string> {
    const form = new URLSearchParams({ username, password, grant_type: '' })
    const session = await this.request<{ access_token: string }>('POST', '/auth/token', undefined, form)
    this.token = session.access_token
    const created = await this.request<{ token: string; id: string }>('POST', '/auth/api-tokens', {
      name: tokenName,
      expires_days: 365,
    })
    this.token = created.token
    this.apiTokenId = created.id
    this.user = username
    return created.token
  }

  tokenId(): string | undefined {
    return this.apiTokenId
  }

  revokeApiToken(tokenId: string): Promise<void> {
    return this.request('DELETE', `/auth/api-tokens/${encodeURIComponent(tokenId)}`)
  }

  async revokeLegacyVscodeToken(token: string): Promise<void> {
    const tokens = await this.request<Array<{ id: string; name: string; prefix: string; revoked_at?: string | null }>>(
      'GET',
      '/auth/api-tokens',
    )
    const record = tokens.find(
      (item) => !item.revoked_at && item.name.startsWith('vscode@') && item.prefix === token.slice(0, 12),
    )
    if (record) await this.revokeApiToken(record.id)
  }

  async username(): Promise<string> {
    if (!this.user) this.user = (await this.request<{ username: string }>('GET', '/auth/me')).username
    return this.user
  }

  listTargets(): Promise<Target[]> {
    return this.request('GET', '/targets')
  }

  reserve(targetId: string, minutes: number): Promise<Reservation> {
    const start = new Date()
    return this.request('POST', '/reservations', {
      target_id: targetId,
      starts_at: start.toISOString(),
      ends_at: new Date(start.getTime() + minutes * 60_000).toISOString(),
    })
  }

  extend(reservationId: string, minutes: number): Promise<Reservation> {
    return this.request('POST', `/reservations/${reservationId}/extend`, { extend_minutes: minutes })
  }

  release(reservationId: string): Promise<Reservation> {
    return this.request('POST', `/reservations/${reservationId}/release`)
  }

  async myReservations(): Promise<Reservation[]> {
    const user = await this.username()
    const all = await this.request<Reservation[]>('GET', '/reservations?status=active')
    return all.filter((reservation) => reservation.user_id === user && reservation.status === 'active')
  }

  openSession(reservationId: string, capabilityType: string): Promise<Session> {
    return this.request('POST', '/sessions', { reservation_id: reservationId, capability_type: capabilityType })
  }

  listSessions(): Promise<Session[]> {
    return this.request('GET', '/sessions')
  }

  closeSession(sessionId: string): Promise<Session> {
    return this.request('POST', `/sessions/${encodeURIComponent(sessionId)}/close`)
  }

  async activeSessions(capabilityType?: string): Promise<Session[]> {
    const sessions = await this.listSessions()
    return sessions.filter((s) => s.status === 'active' && (!capabilityType || s.capability_type === capabilityType))
  }

  execute(sessionId: string, operation: string, params: Record<string, unknown> = {}) {
    return this.request<{ message: string; data: Record<string, unknown> }>('POST', `/sessions/${sessionId}/execute`, {
      operation,
      params,
    })
  }

  serialWrite(sessionId: string, text: string) {
    return this.request('POST', `/sessions/${sessionId}/serial/write`, { text })
  }

  /** Long read: returns as soon as the device prints something, or after waitMs. */
  async serialRead(sessionId: string, waitMs = 2000): Promise<string> {
    const result = await this.request<{ data: { data_text?: string } | null }>(
      'GET',
      `/sessions/${sessionId}/serial/read?size=65536&wait_ms=${waitMs}`,
    )
    return result.data?.data_text ?? ''
  }

  private websocket(sessionId: string, kind: 'serial' | 'tunnel'): Socket {
    const url = `${this.baseUrl.replace(/\/$/, '').replace(/^http/, 'ws')}/api/v1/sessions/${encodeURIComponent(
      sessionId,
    )}/${kind}/ws`
    const socket = this.socketFactory(url)
    socket.once('open', () => socket.send(JSON.stringify({ type: 'auth', token: this.token ?? '' })))
    return socket
  }

  serialWebSocket(sessionId: string): Socket {
    return this.websocket(sessionId, 'serial')
  }

  tunnelWebSocket(sessionId: string): Socket {
    return this.websocket(sessionId, 'tunnel')
  }

  joinWaitlist(targetId: string, minutes: number): Promise<WaitlistEntry> {
    return this.request('POST', '/waitlist', {
      target_id: targetId,
      duration_minutes: minutes,
      note: null,
    })
  }

  listWaitlist(): Promise<WaitlistEntry[]> {
    return this.request('GET', '/waitlist')
  }

  leaveWaitlist(entryId: string): Promise<WaitlistEntry> {
    return this.request('DELETE', `/waitlist/${encodeURIComponent(entryId)}`)
  }

  async uploadArtifact(path: string, description?: string): Promise<Artifact> {
    const data = await readFile(path)
    const form = new FormData()
    form.append('file', new Blob([data]), basename(path))
    if (description) form.append('description', description)
    return this.request('POST', '/artifacts', undefined, undefined, form)
  }

  listArtifacts(): Promise<Artifact[]> {
    return this.request('GET', '/artifacts')
  }

  deleteArtifact(artifactId: string): Promise<void> {
    return this.request('DELETE', `/artifacts/${encodeURIComponent(artifactId)}`)
  }

  deploy(sessionId: string, params: { artifact_id?: string; url?: string; sha256?: string }) {
    return this.request<{ message: string; data: Record<string, unknown> }>(
      'POST',
      `/sessions/${encodeURIComponent(sessionId)}/execute`,
      { operation: 'deploy', params },
    )
  }

  openFileSession(
    sessionId: string,
    payload: { username: string; password?: string; private_key?: string; passphrase?: string },
  ): Promise<{ session_id: string; protocol: FileTransferProtocol; connected: boolean; root: '/' }> {
    return this.request('POST', `/sessions/${encodeURIComponent(sessionId)}/files/open`, payload)
  }

  listSessionFiles(
    sessionId: string,
    path = '/',
  ): Promise<{ session_id: string; path: string; entries: FileEntry[]; truncated: boolean }> {
    const query = new URLSearchParams({ path })
    return this.request('GET', `/sessions/${encodeURIComponent(sessionId)}/files?${query}`)
  }

  reserveFileUpload(
    sessionId: string,
    path: string,
    sizeBytes: number,
    sha256: string,
  ): Promise<FileTransfer> {
    return this.request('POST', `/sessions/${encodeURIComponent(sessionId)}/files/upload`, {
      path,
      size_bytes: sizeBytes,
      sha256,
    })
  }

  async uploadFileContent(sessionId: string, transferId: string, data: Uint8Array): Promise<FileTransfer> {
    const headers: Record<string, string> = {}
    if (this.token) headers.Authorization = `Bearer ${this.token}`
    headers['Content-Type'] = 'application/octet-stream'
    headers['Content-Length'] = String(data.byteLength)
    const body = Buffer.from(data)
    const response = await this.doFetch(
      `${this.baseUrl.replace(/\/$/, '')}/api/v1/sessions/${encodeURIComponent(sessionId)}/files/transfers/${encodeURIComponent(transferId)}/upload-content`,
      {
        method: 'PUT',
        headers,
        body,
      },
    )
    if (!response.ok) throw new HubError(response.status, await detail(response))
    return (await response.json()) as FileTransfer
  }

  reserveFileDownload(sessionId: string, path: string): Promise<FileTransfer> {
    return this.request('POST', `/sessions/${encodeURIComponent(sessionId)}/files/download`, { path })
  }

  getFileTransfer(sessionId: string, transferId: string): Promise<FileTransfer> {
    return this.request(
      'GET',
      `/sessions/${encodeURIComponent(sessionId)}/files/transfers/${encodeURIComponent(transferId)}`,
    )
  }

  getFileTransferContent(sessionId: string, transferId: string): Promise<Uint8Array> {
    return this.requestBytes(
      'GET',
      `/sessions/${encodeURIComponent(sessionId)}/files/transfers/${encodeURIComponent(transferId)}/content`,
    )
  }

  closeFileSession(sessionId: string): Promise<{ connected: false }> {
    return this.request('POST', `/sessions/${encodeURIComponent(sessionId)}/files/close`)
  }

  searchTranscripts(text: string, targetId?: string): Promise<{ hits: TranscriptHit[]; truncated: boolean }> {
    const query = new URLSearchParams({ q: text, days: '30' })
    if (targetId) query.set('target_id', targetId)
    return this.request('GET', `/transcripts/search?${query}`)
  }

  myTeams(): Promise<string[]> {
    return this.request('GET', '/teams/mine')
  }

  listTeams(): Promise<Team[]> {
    return this.request('GET', '/teams')
  }

  usageReport(days = 30): Promise<Record<string, unknown>> {
    const end = new Date()
    const start = new Date(end.getTime() - days * 24 * 60 * 60 * 1000)
    const query = new URLSearchParams({ from: start.toISOString(), to: end.toISOString() })
    return this.request('GET', `/reports/usage?${query}`)
  }
}
