import React from 'react'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter, Route, Routes } from 'react-router'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import * as api from '../services/api'
import type { Session, Target } from '../services/types'
import SessionWorkspace from './SessionWorkspace'

vi.mock('../services/api')
vi.mock('../components/SerialConsole', () => ({
  default: ({ sessionId }: { sessionId: string }) => <div>console for {sessionId}</div>,
}))
vi.mock('../components/TerminalConsole', () => ({
  default: ({ sessionId, protocol }: { sessionId: string; protocol: string }) => (
    <div>{protocol} terminal for {sessionId}</div>
  ),
}))

function makeSession(capability_type: Session['capability_type'], status = 'active'): Session {
  return {
    id: 's1', reservation_id: 'r1', target_id: 't1', user_id: 'alice', capability_type, capability_id: 'c1', status,
    expires_at: '2030-01-01T00:00:00Z', ended_at: null, created_at: '2030-01-01T00:00:00Z', updated_at: '2030-01-01T00:00:00Z',
  }
}

const target: Target = {
  id: 't1', name: 'BOARD-7', description: null, vendor: null, board_model: null, serial_number: null, lab_name: null,
  location: null, status: 'available', status_reason: null, enabled: true, created_at: '', updated_at: '',
  capabilities: [{ id: 'c1', target_id: 't1', name: 'Relay', capability_type: 'power', enabled: true, hosting: 'server', mode: 'dd', created_at: '', updated_at: '' }],
}

function result(operation: string, data: Record<string, unknown> = {}) {
  return { session_id: 's1', capability_type: 'power' as const, operation, message: `${operation} ok`, data }
}

function renderWorkspace() {
  return render(
    <MemoryRouter initialEntries={['/sessions/s1']}>
      <Routes>
        <Route path="/sessions/:sessionId" element={<SessionWorkspace />} />
      </Routes>
    </MemoryRouter>,
  )
}

describe('SessionWorkspace', () => {
  beforeEach(() => {
    vi.resetAllMocks()
    vi.mocked(api.getTarget).mockResolvedValue(target)
    vi.spyOn(window, 'confirm').mockReturnValue(true)
  })
  afterEach(cleanup)

  it('mounts the WebSocket console for serial sessions', async () => {
    vi.mocked(api.getSession).mockResolvedValue(makeSession('serial'))
    vi.mocked(api.listSessionOperations).mockResolvedValue({ session_id: 's1', capability_type: 'serial', operations: ['open'] })
    renderWorkspace()
    expect(await screen.findByText('console for s1')).toBeInTheDocument()
  })

  it('shows how to connect SSH, Telnet and GDB through the tunnel', async () => {
    vi.mocked(api.getSession).mockResolvedValue(makeSession('tunnel'))
    vi.mocked(api.listSessionOperations).mockResolvedValue({ session_id: 's1', capability_type: 'tunnel', operations: ['open'] })
    renderWorkspace()
    expect(await screen.findByText('Connect from your computer')).toBeInTheDocument()
    expect(screen.getByLabelText('SSH command').textContent).toContain('tunnel s1 --local-port 2222')
    expect(screen.getByLabelText('GDB (debugger) command').textContent).toContain('target remote :3333')
    expect(screen.getByLabelText('SSH (one command) command').textContent).toContain('--stdio')
  })

  it.each(['ssh', 'telnet'] as const)('mounts the browser %s terminal', async (protocol) => {
    vi.mocked(api.getSession).mockResolvedValue(makeSession(protocol))
    vi.mocked(api.listSessionOperations).mockResolvedValue({
      session_id: 's1',
      capability_type: protocol,
      operations: ['open', 'read', 'write', 'resize', 'close'],
    })
    renderWorkspace()
    expect(await screen.findByText(`${protocol} terminal for s1`)).toBeInTheDocument()
    expect(screen.queryByText('Connect from your computer')).toBeNull()
  })

  it('shows power state, offers only supported operations and confirms destructive ones', async () => {
    vi.mocked(api.getSession).mockResolvedValue(makeSession('power'))
    vi.mocked(api.listSessionOperations).mockResolvedValue({ session_id: 's1', capability_type: 'power', operations: ['on', 'off', 'status'] })
    vi.mocked(api.executeSessionOperation).mockImplementation(async (_id, op) =>
      result(op, { power: op === 'off' ? 'off' : 'on', confirmed: true }))

    renderWorkspace()

    await waitFor(() => expect(api.executeSessionOperation).toHaveBeenCalledWith('s1', 'status'))
    expect(await screen.findByLabelText('power state')).toHaveTextContent('ON')
    expect(screen.queryByRole('button', { name: 'Power cycle' })).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: 'Power off' }))
    await waitFor(() => expect(screen.getByLabelText('power state')).toHaveTextContent('OFF'))
    expect(window.confirm).toHaveBeenCalled()
    expect(screen.getByText(/BOARD-7/)).toBeInTheDocument()
  })

  it('shows ended sessions as read-only', async () => {
    vi.mocked(api.getSession).mockResolvedValue(makeSession('serial', 'closed'))
    renderWorkspace()
    expect(await screen.findByText(/This session is closed/)).toBeInTheDocument()
    expect(api.listSessionOperations).not.toHaveBeenCalled()
    expect(screen.getByRole('button', { name: 'Download console log' })).toBeInTheDocument()
  })
  it.each(['ftp', 'sftp'] as const)('mounts the file manager for %s sessions', async (protocol) => {
    vi.mocked(api.getSession).mockResolvedValue(makeSession(protocol))
    vi.mocked(api.listSessionOperations).mockResolvedValue({ session_id: 's1', capability_type: protocol, operations: [] })
    renderWorkspace()
    expect(await screen.findByText(`${protocol.toUpperCase()} file browser`)).toBeInTheDocument()
    expect(screen.queryByText('Operations')).toBeNull()
  })
})
