import React, { useEffect, useMemo, useState } from 'react'

import Toast from '../../components/Toast'
import {
  ApiError,
  createAgentEnrollment,
  disableAgent,
  enableAgent,
  getAgentConfig,
  listAgentEnrollments,
  listAgentConfigVersions,
  listAgents,
  listTargets,
  publishAgentConfig,
  revokeAgentCredential,
} from '../../services/api'
import type {
  Agent,
  AgentConfigState,
  AgentConfigVersion,
  AgentEnrollment,
  AgentManagedResource,
  Target,
} from '../../services/types'
import { copyText } from '../../utils/clipboard'
import { errorMessage, prettyDate } from '../../utils/ui'

function newTechnicalResourceId(): string {
  const bytes = crypto.getRandomValues(new Uint8Array(16))
  return `managed:${Array.from(bytes, (value) => value.toString(16).padStart(2, '0')).join('')}`
}

function newDirectTunnel(index: number): AgentManagedResource {
  return {
    resource_key: newTechnicalResourceId(),
    resource_type: 'tunnel',
    display_name: `Managed tunnel ${index + 1}`,
    metadata: { host: '', port: 22, protocol: 'tcp' },
  }
}

function newFileMetadata(resourceType: 'ftp' | 'sftp'): Extract<
  AgentManagedResource,
  { resource_type: 'ftp' | 'sftp' }
>['metadata'] {
  return resourceType === 'ftp'
    ? {
        host: '',
        port: 21,
        passive_port_min: 50000,
        passive_port_max: 50031,
        root: '/',
      }
    : {
        host: '',
        port: 22,
        root: '/',
        host_key_sha256: '',
      }
}

function validRemoteRoot(root: string): boolean {
  return (
    root.length <= 4096
    && root.startsWith('/')
    && !root.includes('\\')
    && !root.includes('\0')
    && (root === '/' || (!root.endsWith('/') && !root.includes('//')))
    && !root.split('/').some((part) => part === '.' || part === '..')
  )
}

function supportsManagedConfig(version: string | null | undefined): boolean {
  if (!version) return false
  const [major = 0, minor = 0] = version
    .split('.')
    .slice(0, 2)
    .map((part) => Number.parseInt(part, 10))
  return major > 0 || (major === 0 && minor >= 3)
}

function AgentManagedConfigEditor({ agent }: { agent: Agent }) {
  const [state, setState] = useState<AgentConfigState | null>(null)
  const [history, setHistory] = useState<AgentConfigVersion[]>([])
  const [resources, setResources] = useState<AgentManagedResource[]>([])
  const [loading, setLoading] = useState(true)
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const managedSupported = supportsManagedConfig(agent.agent_version)

  async function load(preserveDraft = false): Promise<void> {
    setLoading(true)
    try {
      const [nextState, versions] = await Promise.all([
        getAgentConfig(agent.id),
        listAgentConfigVersions(agent.id),
      ])
      setState(nextState)
      setHistory(versions)
      if (!preserveDraft) setResources(nextState.config?.resources || [])
    } catch (loadError) {
      setError(errorMessage(loadError))
    } finally {
      setLoading(false)
    }
  }

  useEffect(() => {
    if (managedSupported) void load()
    else setLoading(false)
  }, [agent.id, managedSupported])

  if (!managedSupported) {
    return (
      <details className="agent-config">
        <summary>Managed configuration</summary>
        <div className="inline-note warn">
          This Agent is running {agent.agent_version || 'an older version'} and does not support
          managed configuration. Upgrade it to Agent 0.3.0 or newer before publishing resources.
        </div>
      </details>
    )
  }

  const profiles = state?.profiles || agent.profiles || []
  const availableProfiles = (resourceType: 'tunnel' | 'ftp' | 'sftp') =>
    profiles.filter((profile) => profile.resource_type === resourceType)

  function validationError(): string | null {
    const keys = new Set<string>()
    for (const resource of resources) {
      if (!resource.resource_key.trim() || !resource.display_name.trim()) {
        return 'Resource name is required.'
      }
      if (keys.has(resource.resource_key)) return 'A technical resource ID must be unique.'
      keys.add(resource.resource_key)
      if ('profile_id' in resource.metadata) {
        const profileId = resource.metadata.profile_id
        if (!availableProfiles(resource.resource_type).some((profile) => profile.profile_id === profileId)) {
          return `Approved profile "${profileId || '(none)'}" is not available on this Agent.`
        }
      } else if (resource.resource_type === 'tunnel') {
        if (
          !resource.metadata.host.trim()
          || !Number.isInteger(resource.metadata.port)
          || resource.metadata.port < 1
          || resource.metadata.port > 65535
        ) {
          return 'Direct tunnels require a host and port from 1 to 65535.'
        }
        if (resource.metadata.protocol === 'ssh'
          && !/^SHA256:[A-Za-z0-9+/_-]{43}=?$/.test(resource.metadata.host_key_sha256)) {
          return 'SSH tunnels require a SHA256:<base64> host-key fingerprint.'
        }
      } else if (resource.resource_type === 'ftp') {
        if (
          !resource.metadata.host.trim()
          || !Number.isInteger(resource.metadata.port)
          || resource.metadata.port < 1
          || resource.metadata.port > 65535
        ) {
          return 'File-transfer endpoints require a host and port from 1 to 65535.'
        }
        if (
          !Number.isInteger(resource.metadata.passive_port_min)
          || !Number.isInteger(resource.metadata.passive_port_max)
          || resource.metadata.passive_port_min < 1
          || resource.metadata.passive_port_max > 65535
          || resource.metadata.passive_port_min > resource.metadata.passive_port_max
        ) {
          return 'FTP passive-port ranges must run from 1 to 65535.'
        }
        if (!validRemoteRoot(resource.metadata.root)) {
          return 'The FTP root must be an absolute path such as / or /firmware.'
        }
      } else if (resource.resource_type === 'sftp') {
        if (
          !resource.metadata.host.trim()
          || !Number.isInteger(resource.metadata.port)
          || resource.metadata.port < 1
          || resource.metadata.port > 65535
        ) {
          return 'File-transfer endpoints require a host and port from 1 to 65535.'
        }
        if (!validRemoteRoot(resource.metadata.root)) {
          return 'The SFTP root must be an absolute path such as / or /firmware.'
        }
        if (!/^SHA256:[A-Za-z0-9+/_-]{43}=?$/.test(resource.metadata.host_key_sha256)) {
          return 'SFTP resources require a SHA256:<base64> host-key fingerprint.'
        }
      }
    }
    return null
  }

  function updateResource(index: number, update: Partial<AgentManagedResource>): void {
    setResources((current) =>
      current.map((resource, resourceIndex) =>
        resourceIndex === index ? ({ ...resource, ...update } as AgentManagedResource) : resource,
      ),
    )
  }

  async function save(): Promise<void> {
    const invalid = validationError()
    if (!state || invalid) {
      if (invalid) setError(invalid)
      return
    }
    setSaving(true)
    setError(null)
    try {
      const next = await publishAgentConfig(agent.id, state.desired_version, {
        schema_version: 1,
        resources,
      })
      setState(next)
      setResources(next.config?.resources || [])
      setHistory(await listAgentConfigVersions(agent.id))
    } catch (saveError) {
      if (
        (saveError instanceof ApiError || (typeof saveError === 'object' && saveError !== null && 'status' in saveError))
        && (saveError as { status?: number }).status === 409
      ) {
        await load(true)
        setError(`Configuration changed elsewhere. Draft retained; review and save again. ${errorMessage(saveError)}`)
      } else {
        setError(errorMessage(saveError))
      }
    } finally {
      setSaving(false)
    }
  }

  const validation = validationError()
  const unchanged = JSON.stringify(resources) === JSON.stringify(state?.config?.resources || [])

  return (
    <details className="agent-config">
      <summary>Managed configuration</summary>
      {loading && !state ? (
        <p className="muted">Loading configuration...</p>
      ) : (
        <div className="agent-config-body">
          <div className="inline-status">
            <strong>Desired version {state?.desired_version || 0}</strong>
            <span>
              Apply: {state?.apply ? state.apply.status : 'local configuration only'}
              {state?.apply?.reported_at ? ` · ${prettyDate(state.apply.reported_at)}` : ''}
            </span>
          </div>
          {state?.apply?.message && <p className="muted small">{state.apply.message}</p>}
          {error && <p className="form-error" role="alert">{error}</p>}

          <div className="agent-config-resources">
            {resources.map((resource, index) => {
              const directMetadata = resource.resource_type === 'tunnel' && 'host' in resource.metadata
                ? resource.metadata
                : null
              const fileMetadata = resource.resource_type !== 'tunnel' && 'host' in resource.metadata
                ? resource.metadata
                : null
              const profileMetadata = 'profile_id' in resource.metadata ? resource.metadata : null
              const profilesForType = availableProfiles(resource.resource_type)
              const resourceCategory = resource.resource_type === 'tunnel' ? 'tunnel' : 'file-transfer'
              return (
                <fieldset className="agent-config-resource" key={index}>
                  <legend>Managed resource {index + 1}</legend>
                  <label>
                    Type
                    <select
                      className="input"
                      value={resourceCategory}
                      onChange={(event) => {
                        const type = event.target.value === 'tunnel' ? 'tunnel' : 'ftp'
                        updateResource(index, {
                          resource_type: type,
                          metadata: type === 'tunnel'
                            ? { host: '', port: 22, protocol: 'tcp' }
                            : newFileMetadata(type),
                        } as Partial<AgentManagedResource>)
                      }}
                    >
                      <option value="tunnel">Tunnel</option>
                      <option value="file-transfer">File transfer</option>
                    </select>
                  </label>
                  <label>
                    Resource name
                    <input
                      className="input"
                      maxLength={255}
                      value={resource.display_name}
                      onChange={(event) => updateResource(index, { display_name: event.target.value })}
                    />
                  </label>
                  {resource.resource_type !== 'tunnel' && (
                    <label>
                      File transfer protocol
                      <select
                        className="input"
                        value={resource.resource_type}
                        onChange={(event) => {
                          const type = event.target.value as 'ftp' | 'sftp'
                          updateResource(index, {
                            resource_type: type,
                            metadata: newFileMetadata(type),
                          } as Partial<AgentManagedResource>)
                        }}
                      >
                        <option value="ftp">FTP</option>
                        <option value="sftp">SFTP</option>
                      </select>
                    </label>
                  )}
                  {resource.resource_type !== 'tunnel' && (
                    <p className="muted small agent-config-note">
                      Configure the board endpoint here. Login credentials are entered by the user when the file session opens.
                    </p>
                  )}
                  {resource.resource_type === 'tunnel' && (
                    <label>
                      Tunnel mode
                      <select
                        className="input"
                        value={directMetadata ? 'direct' : 'profile'}
                        onChange={(event) =>
                          updateResource(index, {
                            metadata: event.target.value === 'direct'
                              ? { host: '', port: 22, protocol: 'tcp' }
                              : { profile_id: '' },
                          })
                        }
                      >
                        <option value="direct">Direct TCP</option>
                        <option value="profile">Local profile</option>
                      </select>
                    </label>
                  )}
                  {resource.resource_type === 'tunnel' && directMetadata ? (
                    <>
                      <label>
                        Protocol
                        <select
                          className="input"
                          value={directMetadata.protocol}
                          onChange={(event) => {
                            const protocol = event.target.value as 'tcp' | 'ssh' | 'telnet' | 'gdb'
                            const metadata = {
                              host: directMetadata.host,
                              port: directMetadata.port,
                              protocol,
                              ...(protocol === 'ssh' ? { host_key_sha256: '' } : {}),
                            } as typeof directMetadata
                            updateResource(index, { metadata })
                          }}
                        >
                          <option value="tcp">Raw TCP</option>
                          <option value="ssh">SSH terminal</option>
                          <option value="telnet">Telnet terminal</option>
                          <option value="gdb">GDB server</option>
                        </select>
                      </label>
                      <label>
                        Host
                        <input
                          className="input"
                          value={directMetadata.host}
                          onChange={(event) =>
                            updateResource(index, {
                              metadata: { ...directMetadata, host: event.target.value },
                            })
                          }
                        />
                      </label>
                      <label>
                        TCP port
                        <input
                          className="input"
                          type="number"
                          min={1}
                          max={65535}
                          value={directMetadata.port}
                          onChange={(event) =>
                            updateResource(index, {
                              metadata: { ...directMetadata, port: Number(event.target.value) },
                            })
                          }
                        />
                      </label>
                      {directMetadata.protocol === 'ssh' && (
                        <label>
                          SSH host-key fingerprint
                          <input
                            className="input mono"
                            placeholder="SHA256:..."
                            value={directMetadata.host_key_sha256}
                            onChange={(event) =>
                              updateResource(index, {
                                metadata: { ...directMetadata, host_key_sha256: event.target.value.trim() },
                              })
                            }
                          />
                        </label>
                      )}
                      <p className="muted small">
                        Browser SSH never trusts an unknown host key. Local profiles supply protocol and pin policy on the Agent.
                      </p>
                    </>
                  ) : resource.resource_type === 'tunnel' ? (
                    <label>
                      Local profile
                      <select
                        className="input"
                        value={profileMetadata?.profile_id || ''}
                        onChange={(event) => updateResource(index, { metadata: { profile_id: event.target.value } })}
                      >
                        <option value="">Select an available profile</option>
                        {profilesForType.map((profile) => (
                          <option key={profile.profile_id} value={profile.profile_id}>{profile.profile_id}</option>
                        ))}
                      </select>
                    </label>
                  ) : fileMetadata ? (
                    <>
                      <p className="muted small">
                        Use an address and port reachable from this Agent, not from the user's browser.
                      </p>
                      <label>
                        Host
                        <input
                          className="input"
                          maxLength={255}
                          value={fileMetadata.host}
                          onChange={(event) =>
                            updateResource(index, {
                              metadata: { ...fileMetadata, host: event.target.value },
                            } as Partial<AgentManagedResource>)
                          }
                        />
                      </label>
                      <label>
                        Port
                        <input
                          className="input"
                          type="number"
                          min={1}
                          max={65535}
                          value={fileMetadata.port}
                          onChange={(event) =>
                            updateResource(index, {
                              metadata: { ...fileMetadata, port: Number(event.target.value) },
                            } as Partial<AgentManagedResource>)
                          }
                        />
                      </label>
                      <label>
                        Root directory
                        <input
                          className="input"
                          maxLength={4096}
                          value={fileMetadata.root}
                          onChange={(event) =>
                            updateResource(index, {
                              metadata: { ...fileMetadata, root: event.target.value },
                            } as Partial<AgentManagedResource>)
                          }
                        />
                      </label>
                      {resource.resource_type === 'ftp' && 'passive_port_min' in fileMetadata && (
                        <>
                          <p className="muted small">
                            FTP requires passive mode and an explicitly enabled Agent opt-in for plaintext FTP.
                          </p>
                          <label>
                            Passive port from
                            <input
                              className="input"
                              type="number"
                              min={1}
                              max={65535}
                              value={fileMetadata.passive_port_min}
                              onChange={(event) =>
                                updateResource(index, {
                                  metadata: {
                                    ...fileMetadata,
                                    passive_port_min: Number(event.target.value),
                                  },
                                })
                              }
                            />
                          </label>
                          <label>
                            Passive port to
                            <input
                              className="input"
                              type="number"
                              min={1}
                              max={65535}
                              value={fileMetadata.passive_port_max}
                              onChange={(event) =>
                                updateResource(index, {
                                  metadata: {
                                    ...fileMetadata,
                                    passive_port_max: Number(event.target.value),
                                  },
                                })
                              }
                            />
                          </label>
                        </>
                      )}
                      {resource.resource_type === 'sftp' && 'host_key_sha256' in fileMetadata && (
                        <label>
                          SFTP host-key fingerprint
                          <input
                            className="input mono"
                            placeholder="SHA256:..."
                            value={fileMetadata.host_key_sha256}
                            onChange={(event) =>
                              updateResource(index, {
                                metadata: {
                                  ...fileMetadata,
                                  host_key_sha256: event.target.value.trim(),
                                },
                              })
                            }
                          />
                        </label>
                      )}
                    </>
                  ) : null}
                  <details className="agent-config-advanced" open={profileMetadata !== null}>
                    <summary>Advanced details</summary>
                    <label>
                      Technical resource ID
                      <input className="input mono" value={resource.resource_key} readOnly />
                    </label>
                    <p className="muted small">
                      Generated by TargetHub and used internally. Keep it unchanged after mapping this resource to a target.
                    </p>
                    {resource.resource_type !== 'tunnel' && (
                      <>
                        <label>
                          Connection source
                          <select
                            className="input"
                            value={profileMetadata ? 'profile' : 'direct'}
                            onChange={(event) =>
                              updateResource(index, {
                                metadata: event.target.value === 'profile'
                                  ? { profile_id: '' }
                                  : newFileMetadata(resource.resource_type),
                              } as Partial<AgentManagedResource>)
                            }
                          >
                            <option value="direct">Direct endpoint</option>
                            <option value="profile">Agent-approved profile</option>
                          </select>
                        </label>
                        {profileMetadata && (
                          <label>
                            Approved profile
                            <select
                              className="input"
                              value={profileMetadata.profile_id}
                              onChange={(event) =>
                                updateResource(index, { metadata: { profile_id: event.target.value } })
                              }
                            >
                              <option value="">Select an approved profile</option>
                              {profilesForType.map((profile) => (
                                <option key={profile.profile_id} value={profile.profile_id}>
                                  {profile.profile_id}
                                </option>
                              ))}
                            </select>
                          </label>
                        )}
                      </>
                    )}
                  </details>
                  {resource.resource_type !== 'tunnel' && profileMetadata && (
                    <p className="muted small">
                      Connection details stay on the Agent and are resolved from the approved profile.
                    </p>
                  )}
                  <button
                    className="button ghost"
                    type="button"
                    onClick={() => setResources((current) => current.filter((_, itemIndex) => itemIndex !== index))}
                  >
                    Remove
                  </button>
                </fieldset>
              )
            })}
          </div>
          <div style={{ display: 'flex', gap: '0.5rem', flexWrap: 'wrap' }}>
            <button className="button secondary" type="button" onClick={() => setResources((current) => [...current, newDirectTunnel(current.length)])}>
              Add managed resource
            </button>
            <button className="button" type="button" onClick={() => void save()} disabled={saving || unchanged || Boolean(validation)}>
              {saving ? 'Publishing...' : 'Save version'}
            </button>
          </div>
          {validation && <p className="muted small">{validation}</p>}

          <div className="table-wrap">
            <table className="table">
              <thead>
                <tr><th>Version</th><th>Published by</th><th>Published</th><th>Digest</th></tr>
              </thead>
              <tbody>
                {history.length ? history.map((item) => (
                  <tr key={item.id}>
                    <td>{item.version}</td>
                    <td>{item.created_by}</td>
                    <td>{prettyDate(item.created_at)}</td>
                    <td className="mono">{item.config_sha256.slice(0, 12)}</td>
                  </tr>
                )) : (
                  <tr><td className="empty" colSpan={4}>No published versions</td></tr>
                )}
              </tbody>
            </table>
          </div>
        </div>
      )}
    </details>
  )
}

export default function AdminAgents() {
  const [platform, setPlatform] = useState<'linux' | 'windows'>('linux')
  const [name, setName] = useState('')
  const [agents, setAgents] = useState<Agent[]>([])
  const [targets, setTargets] = useState<Target[]>([])
  const [showAll, setShowAll] = useState(false)
  const [enrollments, setEnrollments] = useState<AgentEnrollment[]>([])
  const [latestEnrollment, setLatestEnrollment] = useState<AgentEnrollment | null>(null)
  const [loading, setLoading] = useState(true)
  const [busy, setBusy] = useState(false)
  const [message, setMessage] = useState<{ kind: 'error' | 'info'; text: string } | null>(null)

  useEffect(() => {
    void load()
  }, [])

  async function load(): Promise<void> {
    setLoading(true)
    setMessage(null)
    try {
      const [agentRows, enrollmentRows, targetRows] = await Promise.all([listAgents(), listAgentEnrollments(), listTargets()])
      setAgents(agentRows)
      setTargets(targetRows)
      setEnrollments(enrollmentRows)
    } catch (error) {
      setMessage({ kind: 'error', text: errorMessage(error) })
    } finally {
      setLoading(false)
    }
  }

  // resource id -> "TARGET · capability" labels, so admins see what each resource is wired to.
  const usedBy = useMemo(() => {
    const map: Record<string, string[]> = {}
    for (const target of targets) {
      for (const capability of target.capabilities || []) {
        if (capability.resource_id) (map[capability.resource_id] ||= []).push(`${target.name} · ${capability.name}`)
      }
    }
    return map
  }, [targets])

  // Network interfaces and raw USB inventory are informational; hide them unless asked.
  const HARDWARE_TYPES = ['serial', 'tunnel']

  async function handleCreate(event: React.FormEvent): Promise<void> {
    event.preventDefault()
    if (!name.trim()) {
      setMessage({ kind: 'error', text: 'Agent name is required.' })
      return
    }
    setBusy(true)
    setMessage(null)
    try {
      const res = await createAgentEnrollment(name)
      setLatestEnrollment(res)
      setName('')
      await load()
    } catch (error) {
      setMessage({ kind: 'error', text: errorMessage(error) })
    } finally {
      setBusy(false)
    }
  }

  async function handleDisable(agentId: string): Promise<void> {
    setBusy(true)
    setMessage(null)
    try {
      await disableAgent(agentId)
      await load()
    } catch (error) {
      setMessage({ kind: 'error', text: errorMessage(error) })
    } finally {
      setBusy(false)
    }
  }

  async function handleEnable(agentId: string): Promise<void> {
    setBusy(true)
    setMessage(null)
    try {
      await enableAgent(agentId)
      await load()
    } catch (error) {
      setMessage({ kind: 'error', text: errorMessage(error) })
    } finally {
      setBusy(false)
    }
  }

  async function handleRevoke(agentId: string): Promise<void> {
    if (!confirm('Revoke current agent credential?')) return
    setBusy(true)
    setMessage(null)
    try {
      await revokeAgentCredential(agentId)
      await load()
    } catch (error) {
      setMessage({ kind: 'error', text: errorMessage(error) })
    } finally {
      setBusy(false)
    }
  }

  async function copyInstallCommand(): Promise<void> {
    if (!latestEnrollment) return
    const command = platform === 'windows'
      ? latestEnrollment.install_command_windows
      : latestEnrollment.install_command
    try {
      await copyText(command || '')
      setMessage({ kind: 'info', text: `${platform === 'windows' ? 'Windows' : 'Linux'} command copied.` })
    } catch (error) {
      setMessage({ kind: 'error', text: errorMessage(error) })
    }
  }

  return (
    <div className="grid" style={{ gap: '1rem' }}>
      {message && <Toast kind={message.kind} text={message.text} onDismiss={() => setMessage(null)} />}

      <div className="card">
        <div className="page-head">
          <h3 style={{ margin: 0 }}>Create enrollment</h3>
          <button className="button ghost" onClick={() => void load()} disabled={loading || busy}>
            {loading ? 'Loading...' : 'Refresh'}
          </button>
        </div>
        <form onSubmit={handleCreate}>
          <div className="grid two">
            <input
              className="input"
              placeholder="Agent name"
              value={name}
              onChange={(event) => setName(event.target.value)}
            />
            <button className="button" type="submit" disabled={busy}>
              {busy ? 'Creating...' : 'Create Enrollment'}
            </button>
          </div>
        </form>
      </div>

      {latestEnrollment && (
        <div className="card">
          <h4 style={{ marginTop: 0 }}>Latest enrollment token</h4>
          <p className="inline-note">Token: {latestEnrollment.token || '-'}</p>
          <p className="muted" style={{ marginBottom: '0.4rem' }}>
            Expires: {prettyDate(latestEnrollment.expires_at)}
          </p>
          <p className="muted">
            Run on the machine next to your hardware (single use, valid for 30 minutes). The installer verifies
            checksums and registers the Agent as a service.
          </p>
          <div className="chip-row">
            <button type="button" className={`chip ${platform === 'linux' ? 'active' : ''}`} onClick={() => setPlatform('linux')}>
              Linux / Raspberry Pi (sudo)
            </button>
            <button type="button" className={`chip ${platform === 'windows' ? 'active' : ''}`} onClick={() => setPlatform('windows')}>
              Windows (PowerShell as Administrator)
            </button>
          </div>
          <pre className="log-console mono" aria-label="install command">
            {(platform === 'windows' ? latestEnrollment.install_command_windows : latestEnrollment.install_command) ||
              'No install command returned.'}
          </pre>
          <button
            className="button ghost"
            type="button"
            onClick={() => void copyInstallCommand()}
          >
            Copy command
          </button>
        </div>
      )}

      <div className="card">
        <div className="page-head">
          <h3 style={{ margin: 0 }}>Agents</h3>
          <label className="muted small" style={{ display: 'flex', gap: '0.4rem', alignItems: 'center' }}>
            <input type="checkbox" checked={showAll} onChange={(event) => setShowAll(event.target.checked)} />
            Show network interfaces and other discovered items
          </label>
        </div>
        <div className="list">
          {!loading && agents.length === 0 && <div className="card">No agents discovered yet.</div>}
          {agents.map((agent) => {
            const online = agent.enabled && agent.status === 'online'
            return (
              <article className="list-item stacked" key={agent.id}>
                <div style={{ display: 'flex', justifyContent: 'space-between', gap: '0.6rem' }}>
                  <div>
                    <div style={{ fontWeight: 700 }}>{agent.name}</div>
                    <div className="muted">
                      Host: {agent.hostname || 'unknown-host'}
                      {agent.platform ? ` · ${agent.platform}` : ''}
                      {agent.agent_version ? ` · agent ${agent.agent_version}` : ''}
                      {agent.agent_build_id ? ` · build ${agent.agent_build_id}` : ''}
                    </div>
                    {agent.agent_sha256 && (
                      <div className="muted small mono">sha256 {agent.agent_sha256}</div>
                    )}
                    <div className="muted">Last seen: {prettyDate(agent.last_seen_at)}</div>
                  </div>
                  <span className={`badge ${online ? 'available' : 'disabled'}`}>{agent.enabled ? agent.status : 'disabled'}</span>
                </div>

                <div className="table-wrap">
                  <table className="table">
                    <thead>
                      <tr>
                        <th>Resource</th>
                        <th>Type</th>
                        <th>Status</th>
                        <th>Used by</th>
                      </tr>
                    </thead>
                    <tbody>
                      {agent.resources.some((resource) => showAll || HARDWARE_TYPES.includes(resource.resource_type)) ? (
                        agent.resources
                          .filter((resource) => showAll || HARDWARE_TYPES.includes(resource.resource_type))
                          .map((resource) => (
                            <tr key={resource.id}>
                              <td>
                                {resource.display_name}
                                {resource.resource_key !== resource.display_name && <div className="muted small mono">{resource.resource_key}</div>}
                              </td>
                              <td>{resource.resource_type}</td>
                              <td>{resource.available ? 'available' : 'unavailable'}</td>
                              <td>{(usedBy[resource.id] || []).join(', ') || <span className="muted">not mapped</span>}</td>
                            </tr>
                          ))
                      ) : (
                        <tr>
                          <td className="empty" colSpan={4}>
                            No serial or tunnel resources reported{showAll ? '' : ' (tick "show" above to see everything discovered)'}
                          </td>
                        </tr>
                      )}
                    </tbody>
                  </table>
                </div>

                <div style={{ display: 'flex', gap: '0.5rem', flexWrap: 'wrap' }}>
                  {agent.enabled ? (
                    <button className="button secondary" onClick={() => void handleDisable(agent.id)} disabled={busy}>
                      Disable
                    </button>
                  ) : (
                    <button className="button" onClick={() => void handleEnable(agent.id)} disabled={busy}>
                      Enable
                    </button>
                  )}
                  <button className="button ghost" onClick={() => void handleRevoke(agent.id)} disabled={busy}>
                    Revoke credential
                  </button>
                </div>
                <AgentManagedConfigEditor agent={agent} />
              </article>
            )
          })}
        </div>
      </div>

      <div className="card">
        <h3 style={{ marginTop: 0 }}>Recent enrollments</h3>
        <div className="table-wrap">
          <table className="table">
            <thead>
              <tr>
                <th>Agent name</th>
                <th>Created</th>
                <th>Expires</th>
                <th>Used</th>
              </tr>
            </thead>
            <tbody>
              {enrollments.length ? (
                enrollments.map((entry) => (
                  <tr key={entry.id}>
                    <td>{entry.agent_name}</td>
                    <td>{prettyDate(entry.created_at)}</td>
                    <td>{prettyDate(entry.expires_at)}</td>
                    <td>{entry.used_at ? prettyDate(entry.used_at) : 'not used'}</td>
                  </tr>
                ))
              ) : (
                <tr>
                  <td className="empty" colSpan={4}>
                    No enrollments
                  </td>
                </tr>
              )}
            </tbody>
          </table>
        </div>
      </div>
    </div>
  )
}
