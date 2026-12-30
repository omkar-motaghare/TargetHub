export type UserRole = 'admin' | 'user' | 'viewer'
export const ROLES: UserRole[] = ['admin', 'user', 'viewer']

export type UserProfile = {
  id: number
  username: string
  roles: string[]
  display_name?: string | null
  email?: string | null
  is_active?: boolean
  last_login_at?: string | null
  created_at: string | null
}

export type UserAdmin = UserProfile

export type TokenPair = {
  access_token: string
  refresh_token?: string | null
  token_type: string
  expires_in?: number | null
}

export type ApiToken = {
  id: string
  name: string
  prefix: string
  created_at: string
  expires_at: string | null
  last_used_at: string | null
  revoked_at: string | null
  token?: string
}

export type UserInvitation = {
  id: string
  email: string
  display_name: string | null
  role: UserRole
  created_by: string
  created_at: string
  expires_at: string
  used_at: string | null
  revoked_at: string | null
  status: 'active' | 'accepted' | 'revoked' | 'expired'
}

export type UserInvitationCreated = UserInvitation & {
  token: string
  registration_url: string
}

export type UserInvitationPublic = Pick<UserInvitation, 'email' | 'display_name' | 'role' | 'expires_at'>

export type CapabilityType =
  | 'serial'
  | 'network'
  | 'ssh'
  | 'telnet'
  | 'ftp'
  | 'sftp'
  | 'gdb'
  | 'jlink'
  | 'power'
  | 'reset'
  | 'deploy'
  | 'tunnel'

export type CapabilityHosting = 'agent' | 'server'

export type TargetCapability = {
  id: string
  target_id: string
  name: string
  capability_type: CapabilityType
  enabled: boolean
  hosting: CapabilityHosting
  /** agent | dd | simulated | serial | unconfigured | invalid */
  mode: string
  // Admin-only fields
  agent_id?: string | null
  resource_id?: string | null
  provider_key?: string | null
  provider_config?: Record<string, unknown>
  created_at: string
  updated_at: string
}

export type TargetState = 'available' | 'reserved' | 'maintenance' | 'retired' | 'disabled'

export type Availability = {
  state: TargetState
  reason: string | null
  reserved_by: string | null
  reserved_until: string | null
  next_reservation_at: string | null
  next_reserved_by: string | null
}

export type Target = {
  id: string
  name: string
  description: string | null
  vendor: string | null
  board_model: string | null
  serial_number: string | null
  lab_name: string | null
  location: string | null
  status: 'available' | 'maintenance' | 'retired'
  status_reason: string | null
  enabled: boolean
  capabilities: TargetCapability[]
  teams?: string[]
  availability?: Availability | null
  created_at: string
  updated_at: string
}

export type Reservation = {
  id: string
  target_id: string
  user_id: string
  starts_at: string
  ends_at: string
  status: string
  note?: string | null
  released_at: string | null
  released_by?: string | null
  created_at: string
  updated_at: string
}

export type WaitlistEntry = {
  id: string
  user_id: string
  target_id: string
  duration_minutes: number
  note: string | null
  status: string
  reservation_id: string | null
  created_at: string
  expires_at: string | null
  fulfilled_at: string | null
  position: number
}

export type WaitlistOverviewQueueEntry = {
  id: string
  user_id: string
  position: number
  duration_minutes: number
  status: string
  queued_at: string
}

export type WaitlistOverviewTarget = {
  target_id: string
  target_name: string
  target_status: string
  current_owner: string | null
  current_reservation_ends_at: string | null
  estimated_available_at: string | null
  estimate_note: string
  queue: WaitlistOverviewQueueEntry[]
}

export type AppNotification = {
  id: string
  kind: string
  message: string
  target_id: string | null
  reservation_id: string | null
  created_at: string
  read_at: string | null
}

export type ReservationPolicy = {
  max_duration_minutes: number
  max_advance_days: number
  max_active_reservations_per_user: number
  max_active_sessions_per_reservation: number
  default_duration_minutes: number
  expiry_warning_minutes: number
  allow_extend_when_waitlisted: boolean
  target_cooldown_minutes: number
  blocked_weekdays: number[]
  overview_waitlist_stale_minutes: number
  overview_ending_soon_alert_count: number
  waitlist_entry_ttl_hours: number
  transcript_retention_days: number
  audit_retention_days: number
}

export type Webhook = {
  id?: string
  name: string
  url: string
  format: 'slack' | 'teams' | 'generic'
  events: string[]
  enabled: boolean
  secret?: string | null
}

export type Session = {
  id: string
  reservation_id: string
  target_id: string
  user_id: string
  capability_type: CapabilityType
  provider_key?: string | null
  capability_id: string | null
  agent_id?: string | null
  resource_id?: string | null
  status: string
  expires_at: string
  ended_at: string | null
  created_at: string
  updated_at: string
}

export type AgentResource = {
  id: string
  agent_id: string
  resource_key: string
  resource_type: string
  display_name: string
  metadata: Record<string, unknown>
  available: boolean
  created_at: string
  updated_at: string
}

export type AgentProfileSummary = {
  profile_id: string
  resource_type: 'tunnel' | 'deploy' | 'ftp' | 'sftp'
}

export type AgentManagedResource =
  | {
      resource_key: string
      resource_type: 'tunnel'
      display_name: string
      metadata:
        | { host: string; port: number; protocol: 'tcp' | 'gdb' }
        | { host: string; port: number; protocol: 'ssh'; host_key_sha256: string }
        | { host: string; port: number; protocol: 'telnet' }
        | { profile_id: string }
    }
  | {
      resource_key: string
      resource_type: 'deploy'
      display_name: string
      metadata: { profile_id: string }
    }
  | {
      resource_key: string
      resource_type: 'ftp'
      display_name: string
      metadata:
        | { host: string; port: number; passive_port_min: number; passive_port_max: number; root: string }
        | { profile_id: string }
    }
  | {
      resource_key: string
      resource_type: 'sftp'
      display_name: string
      metadata:
        | { host: string; port: number; root: string; host_key_sha256: string }
        | { profile_id: string }
    }

export type AgentManagedConfig = {
  schema_version: 1
  resources: AgentManagedResource[]
}

export type AgentConfigApply = {
  version: number
  status: 'pending' | 'applied' | 'failed' | 'rolled_back'
  message: string
  digest: string
  attempts: number
  reported_at: string | null
}

export type AgentConfigState = {
  agent_id: string
  desired_version: number
  config: AgentManagedConfig | null
  config_sha256: string | null
  apply: AgentConfigApply | null
  profiles: AgentProfileSummary[]
}

export type AgentConfigVersion = {
  id: string
  agent_id: string
  version: number
  schema_version: number
  config: AgentManagedConfig
  config_sha256: string
  created_by: string
  created_at: string
  updated_at: string
}

export type Agent = {
  id: string
  name: string
  hostname: string | null
  status: string
  enabled: boolean
  last_seen_at: string | null
  agent_version?: string | null
  agent_build_id?: string | null
  agent_sha256?: string | null
  platform?: string | null
  credential_prefix: string | null
  credential_created_at: string | null
  credential_revoked_at: string | null
  profiles: AgentProfileSummary[]
  resources: AgentResource[]
}

export type AgentEnrollment = {
  id: string
  agent_name: string
  expires_at: string
  used_at: string | null
  agent_id: string | null
  created_at: string
  token: string | null
  targethub_url: string | null
  install_command: string | null
  install_command_windows?: string | null
}

export type AuditEntry = {
  id: string
  user_id: string | null
  action: string
  target_id: string | null
  session_id: string | null
  provider_key: string | null
  capability_type: string | null
  operation: string | null
  success: boolean
  detail: string | null
  created_at: string
}

export type SessionOperationList = {
  session_id: string
  capability_type: CapabilityType
  operations: string[]
}

export type ProviderResult = {
  session_id: string
  capability_type: CapabilityType
  operation: string
  message: string
  data: Record<string, unknown> | null
  operation_id?: string
  status?: string
}

export type OperationStatus = {
  operation_id: string
  operation: string
  status: 'pending' | 'in_progress' | 'completed' | 'failed' | 'cancelled' | 'timed_out'
  message: string | null
  data: Record<string, unknown> | null
  requested_at: string
  completed_at: string | null
}

export type FileTransferProtocol = 'ftp' | 'sftp'

export type FileEntry = {
  name: string
  path: string
  kind: 'file' | 'directory'
  size_bytes: number | null
  modified_at: string | null
}

export type FileList = {
  session_id: string
  path: string
  entries: FileEntry[]
  truncated: boolean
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

export type TargetCreateInput = {
  name: string
  description?: string | null
  vendor?: string | null
  board_model?: string | null
  serial_number?: string | null
  lab_name?: string | null
  location?: string | null
  enabled?: boolean
  status?: Target['status']
  status_reason?: string | null
  capabilities?: TargetCapabilityCreateInput[]
}

export type TargetUpdateInput = Partial<TargetCreateInput>

export type TargetCapabilityCreateInput = {
  name: string
  capability_type: CapabilityType
  agent_id?: string | null
  resource_id?: string | null
  provider_key?: string | null
  provider_config?: Record<string, unknown>
  enabled?: boolean
}

export type TargetCapabilityUpdateInput = Partial<TargetCapabilityCreateInput>

export type SystemIssue = {
  severity: 'error' | 'warning'
  message: string
  target_id: string | null
  target_name: string | null
}

export type SystemOverview = {
  version: string
  environment: string
  database: string
  public_url: string
  simulation_enabled: boolean
  scheduler_enabled: boolean
  targets: { total: number } & Record<string, number>
  reservations_active: number
  sessions_active: number
  reservations_ending_soon: number
  waitlist_waiting: number
  waitlist_processing: number
  waitlist_fulfilled: number
  waitlist_cancelled: number
  waitlist_expired: number
  waitlist_oldest_waiting_minutes: number | null
  health_checks_enabled: number
  health_checks_failing: number
  targets_maintenance_by_check: number
  file_transfers_active: number
  file_transfers_ready: number
  users: { total: number; active: number }
  agents: { total: number; online: number; disabled: number }
  issue_counts?: { total: number; errors: number; warnings: number }
  issues: SystemIssue[]
}

export type PowerCheckResult = {
  success: boolean
  message: string
  data: Record<string, unknown> | null
}

export type Artifact = {
  id: string
  name: string
  description: string | null
  size_bytes: number
  sha256: string
  content_type: string | null
  uploaded_by: string
  created_at: string
}

export type HealthCheckInput = {
  enabled: boolean
  boot_pattern: string
  interval_minutes: number
  boot_timeout_seconds: number
  power_operation: 'cycle' | 'reset' | 'on'
  failure_threshold: number
  auto_maintenance: boolean
}

export type HealthCheck = HealthCheckInput & {
  target_id: string
  next_run_at: string | null
  last_run_at: string | null
  last_status: 'passed' | 'failed' | 'skipped' | null
  last_message: string | null
  consecutive_failures: number
  maintenance_by_check: boolean
}

export type HealthCheckResult = {
  status: 'passed' | 'failed' | 'skipped'
  message: string
  duration_seconds: number
  trigger: 'schedule' | 'manual'
  started_at: string
}

export type UsageReport = {
  period: { from: string; to: string; hours: number }
  totals: {
    targets: number
    reservations: number
    users: number
    booked_hours: number
    idle_reservations: number
    idle_hours: number
    idle_share_percent: number
  }
  targets: {
    target_id: string
    name: string
    reservations: number
    users: number
    booked_hours: number
    utilisation_percent: number
    idle_reservations: number
    idle_hours: number
  }[]
  users: {
    user_id: string
    reservations: number
    targets: number
    booked_hours: number
    idle_reservations: number
    idle_hours: number
  }[]
  teams: { team: string; members: number; active_users: number; reservations: number; booked_hours: number; idle_hours: number }[]
  idle: { reservation_id: string; target: string; user_id: string; starts_at: string; hours_held: number; note: string | null }[]
  waitlist: {
    entries: number
    fulfilled: number
    waiting: number
    cancelled: number
    expired: number
    status_counts?: { fulfilled: number; waiting: number; cancelled: number; expired: number }
    average_wait_minutes: number | null
    median_wait_minutes?: number | null
    p95_wait_minutes?: number | null
    longest_wait_minutes: number | null
  }
}

export type UsageCsvKind = 'targets' | 'users' | 'teams' | 'idle' | 'waitlist'

export type Team = {
  id: string
  name: string
  description: string | null
  members: string[]
  target_ids: string[]
}

export type TeamInput = { name?: string; description?: string | null; members?: string[]; target_ids?: string[] }
