import React from 'react'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import * as api from '../../services/api'
import type { Agent, AgentConfigState, Target } from '../../services/types'
import AdminAgents from './Agents'

vi.mock('../../services/api')

const agent: Agent = {
  id: 'agent-1',
  name: 'lab-agent',
  hostname: 'lab-host',
  status: 'online',
  enabled: true,
  last_seen_at: '2026-12-25T08:00:00Z',
  agent_version: '0.3.0',
  agent_build_id: 'sha.1234abcd5678',
  agent_sha256: 'b'.repeat(64),
  platform: 'linux',
  credential_prefix: 'agent_abc',
  credential_created_at: '2026-12-25T08:00:00Z',
  credential_revoked_at: null,
  profiles: [
    { profile_id: 'gdb-local', resource_type: 'tunnel' },
  ],
  resources: [],
}

function state(overrides: Partial<AgentConfigState> = {}): AgentConfigState {
  return {
    agent_id: agent.id,
    desired_version: 0,
    config: { schema_version: 1, resources: [] },
    config_sha256: null,
    apply: null,
    profiles: agent.profiles,
    ...overrides,
  }
}

describe('Admin Agents managed configuration', () => {
  beforeEach(() => {
    vi.mocked(api.listAgents).mockResolvedValue([agent])
    vi.mocked(api.listAgentEnrollments).mockResolvedValue([])
    vi.mocked(api.listTargets).mockResolvedValue([] as Target[])
    vi.mocked(api.getAgentConfig).mockResolvedValue(state())
    vi.mocked(api.listAgentConfigVersions).mockResolvedValue([])
  })

  afterEach(() => {
    cleanup()
    vi.clearAllMocks()
    vi.restoreAllMocks()
  })

  it('loads apply status and immutable history', async () => {
    vi.mocked(api.getAgentConfig).mockResolvedValue(state({
      desired_version: 2,
      apply: {
        version: 2,
        status: 'rolled_back',
        message: '<policy rejected>',
        digest: 'b'.repeat(64),
        attempts: 1,
        reported_at: '2026-12-25T08:30:00Z',
      },
    }))
    vi.mocked(api.listAgentConfigVersions).mockResolvedValue([{
      id: 'version-2',
      agent_id: agent.id,
      version: 2,
      schema_version: 1,
      config: { schema_version: 1, resources: [] },
      config_sha256: 'b'.repeat(64),
      created_by: 'admin',
      created_at: '2026-12-25T08:20:00Z',
      updated_at: '2026-12-25T08:20:00Z',
    }])
    render(<AdminAgents />)
    expect(await screen.findByText('Desired version 2')).toBeInTheDocument()
    expect(screen.getByText(/Apply: rolled_back/)).toBeInTheDocument()
    expect(screen.getByText('<policy rejected>')).toBeInTheDocument()
    expect(screen.getByText('admin')).toBeInTheDocument()
  })

  it('publishes structured direct TCP config without command or serial controls', async () => {
    vi.mocked(api.publishAgentConfig).mockResolvedValue(state({
      desired_version: 1,
      config: {
        schema_version: 1,
        resources: [{
          resource_key: 'tunnel:board-ssh',
          resource_type: 'tunnel',
          display_name: 'Board SSH',
          metadata: { host: '192.168.50.21', port: 22, protocol: 'tcp' },
        }],
      },
    }))
    render(<AdminAgents />)
    await screen.findByText('Desired version 0')
    fireEvent.click(screen.getByRole('button', { name: 'Add managed resource' }))
    expect(screen.getByLabelText('Technical resource ID')).toHaveAttribute('readonly')
    fireEvent.change(screen.getByLabelText('Resource name'), { target: { value: 'Board SSH' } })
    fireEvent.change(screen.getByLabelText('Host'), { target: { value: '192.168.50.21' } })

    expect(screen.queryByRole('option', { name: /serial|power|deploy/i })).not.toBeInTheDocument()
    expect(screen.queryByLabelText(/command|secret/i)).not.toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Save version' }))
    await waitFor(() => expect(api.publishAgentConfig).toHaveBeenCalled())
    const [id, expectedVersion, published] = vi.mocked(api.publishAgentConfig).mock.calls[0]
    expect(id).toBe(agent.id)
    expect(expectedVersion).toBe(0)
    expect(published.resources[0].metadata).toEqual({
      host: '192.168.50.21', port: 22, protocol: 'tcp',
    })
    expect(JSON.stringify(published)).not.toMatch(/command|secret/i)
  })

  it('keeps managed resource inputs focused while typing resource names', async () => {
    render(<AdminAgents />)
    await screen.findByText('Desired version 0')
    fireEvent.click(screen.getByRole('button', { name: 'Add managed resource' }))
    const input = screen.getByLabelText('Resource name')
    input.focus()
    fireEvent.change(input, { target: { value: 'Board SSH' } })

    expect(screen.getByLabelText('Resource name')).toBe(input)
    expect(input).toHaveFocus()
  })

  it('uses direct file transfer fields with an FTP or SFTP protocol selector', async () => {
    vi.mocked(api.publishAgentConfig).mockResolvedValue(state({
      desired_version: 1,
      config: {
        schema_version: 1,
        resources: [{
          resource_key: 'managed:test-resource',
          resource_type: 'sftp',
          display_name: 'Board files',
          metadata: {
            host: '192.168.2.220',
            port: 22,
            root: '/firmware',
            host_key_sha256: `SHA256:${'A'.repeat(43)}`,
          },
        }],
      },
    }))
    render(<AdminAgents />)
    await screen.findByText('Desired version 0')
    fireEvent.click(screen.getByRole('button', { name: 'Add managed resource' }))
    fireEvent.change(screen.getByLabelText('Type'), { target: { value: 'file-transfer' } })

    expect(screen.getByRole('option', { name: 'File transfer' })).toBeInTheDocument()
    expect(screen.queryByRole('option', { name: 'FTP files' })).not.toBeInTheDocument()
    expect(screen.getByLabelText('File transfer protocol')).toHaveValue('ftp')
    expect(screen.getByLabelText('Passive port from')).toHaveValue(50000)
    fireEvent.change(screen.getByLabelText('File transfer protocol'), { target: { value: 'sftp' } })
    fireEvent.change(screen.getByLabelText('Resource name'), { target: { value: 'Board files' } })
    fireEvent.change(screen.getByLabelText('Host'), { target: { value: '192.168.2.220' } })
    fireEvent.change(screen.getByLabelText('Root directory'), { target: { value: '/firmware' } })
    fireEvent.change(screen.getByLabelText('SFTP host-key fingerprint'), {
      target: { value: `SHA256:${'A'.repeat(43)}` },
    })
    fireEvent.click(screen.getByRole('button', { name: 'Save version' }))

    await waitFor(() => expect(api.publishAgentConfig).toHaveBeenCalled())
    const published = vi.mocked(api.publishAgentConfig).mock.calls[0][2]
    expect(published.resources[0]).toMatchObject({
      resource_type: 'sftp',
      metadata: {
        host: '192.168.2.220',
        port: 22,
        root: '/firmware',
        host_key_sha256: `SHA256:${'A'.repeat(43)}`,
      },
    })
    expect(published.resources[0].resource_key).toMatch(/^managed:/)
  })

  it('blocks an unavailable profile', async () => {
    vi.mocked(api.getAgentConfig).mockResolvedValue(state({
      desired_version: 1,
      config: {
        schema_version: 1,
        resources: [{
          resource_key: 'tunnel:old',
          resource_type: 'tunnel',
          display_name: 'Old tunnel',
          metadata: { profile_id: 'retired-profile' },
        }],
      },
    }))
    render(<AdminAgents />)
    expect(await screen.findByText(/not available on this Agent/)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Save version' })).toBeDisabled()
    expect(screen.getByRole('option', { name: 'gdb-local' })).toBeInTheDocument()
  })

  it('retains a draft and reloads the expected version on conflict', async () => {
    vi.mocked(api.getAgentConfig)
      .mockResolvedValueOnce(state())
      .mockResolvedValueOnce(state({ desired_version: 1 }))
    vi.mocked(api.publishAgentConfig).mockRejectedValue(Object.assign(new Error('stale write'), { status: 409 }))
    render(<AdminAgents />)
    await screen.findByText('Desired version 0')
    fireEvent.click(screen.getByRole('button', { name: 'Add managed resource' }))
    fireEvent.change(screen.getByLabelText('Host'), { target: { value: '192.168.50.21' } })
    fireEvent.click(screen.getByRole('button', { name: 'Save version' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('Configuration changed elsewhere')
    expect(screen.getByLabelText('Host')).toHaveValue('192.168.50.21')
    await waitFor(() => expect(api.getAgentConfig).toHaveBeenCalledTimes(2))
  })

  it('blocks managed configuration on older Agent runtimes', async () => {
    vi.mocked(api.listAgents).mockResolvedValue([{ ...agent, agent_version: '0.2.0' }])
    render(<AdminAgents />)
    fireEvent.click(await screen.findByText('Managed configuration'))
    expect(screen.getByText(/does not support managed configuration/)).toBeInTheDocument()
    expect(api.getAgentConfig).not.toHaveBeenCalled()
  })
})
