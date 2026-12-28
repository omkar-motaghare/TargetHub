import React, { useEffect, useMemo, useState } from 'react'
import { useNavigate } from 'react-router'

import StateBadge from '../components/StateBadge'
import Toast from '../components/Toast'
import {
  createReservation,
  closeSession,
  createSession,
  executeSessionOperation,
  getPolicy,
  joinWaitlist,
  listReservations,
  listSessions,
  listTargets,
  releaseReservation,
} from '../services/api'
import { useAuth } from '../services/auth'
import type { Reservation, ReservationPolicy, Session, Target, TargetCapability } from '../services/types'
import {
  capabilityModeLabel,
  errorMessage,
  formatDuration,
  prettyTime,
  relativeTime,
  targetState,
  toLocalInputValue,
} from '../utils/ui'

const REFRESH_MS = 30_000
const PRESETS = [30, 60, 120, 240, 480]

type Dialog = { kind: 'reserve' | 'waitlist'; target: Target } | null

function ReserveDialog({
  dialog,
  policy,
  onClose,
  onDone,
}: {
  dialog: NonNullable<Dialog>
  policy: ReservationPolicy | null
  onClose: () => void
  onDone: (text: string) => void
}) {
  const maxMinutes = policy?.max_duration_minutes ?? 480
  const presets = PRESETS.filter((minutes) => minutes <= maxMinutes)
  const [duration, setDuration] = useState<number>(Math.min(policy?.default_duration_minutes ?? 60, maxMinutes))
  const [startLater, setStartLater] = useState(false)
  const [startsAt, setStartsAt] = useState(toLocalInputValue(new Date()))
  const [note, setNote] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const { kind, target } = dialog

  async function submit(event: React.FormEvent): Promise<void> {
    event.preventDefault()
    setBusy(true)
    setError(null)
    try {
      if (kind === 'waitlist') {
        const entry = await joinWaitlist({ target_id: target.id, duration_minutes: duration, note: note || null })
        onDone(
          entry.status === 'fulfilled'
            ? `${target.name} was free and is now reserved for you.`
            : `You are #${entry.position} in the queue for ${target.name}. It will be reserved for you automatically.`,
        )
      } else {
        const start = startLater ? new Date(startsAt) : new Date()
        const end = new Date(start.getTime() + duration * 60_000)
        await createReservation({
          target_id: target.id,
          starts_at: start.toISOString(),
          ends_at: end.toISOString(),
          note: note || null,
        })
        onDone(`${target.name} reserved until ${prettyTime(end.toISOString())}.`)
      }
    } catch (failure) {
      setError(errorMessage(failure))
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="modal-backdrop" role="presentation" onClick={onClose}>
      <form className="modal card" role="dialog" aria-label={kind === 'reserve' ? 'Reserve target' : 'Join waitlist'}
        onClick={(event) => event.stopPropagation()} onSubmit={(event) => void submit(event)}>
        <h3 style={{ marginTop: 0 }}>{kind === 'reserve' ? `Reserve ${target.name}` : `Wait for ${target.name}`}</h3>
        {kind === 'waitlist' && (
          <p className="muted">
            {target.availability?.reserved_by
              ? `${target.availability.reserved_by} has it until ${prettyTime(target.availability.reserved_until)}. `
              : ''}
            You will get it automatically for the chosen duration as soon as it is free.
          </p>
        )}
        <div className="muted">Duration</div>
        <div className="chip-row">
          {presets.map((minutes) => (
            <button key={minutes} type="button" className={`chip ${duration === minutes ? 'active' : ''}`}
              onClick={() => setDuration(minutes)}>
              {formatDuration(minutes)}
            </button>
          ))}
          <label className="inline">
            <input className="input narrow" type="number" min={5} max={maxMinutes} step={5} value={duration}
              aria-label="duration in minutes" onChange={(event) => setDuration(Number(event.target.value))} /> min
          </label>
        </div>
        {kind === 'reserve' && (
          <label className="inline" style={{ marginTop: '0.6rem' }}>
            <input type="checkbox" checked={startLater} onChange={(event) => setStartLater(event.target.checked)} />
            Start later
          </label>
        )}
        {kind === 'reserve' && startLater && (
          <input className="input" type="datetime-local" aria-label="start time" value={startsAt}
            onChange={(event) => setStartsAt(event.target.value)} />
        )}
        <label style={{ display: 'block', marginTop: '0.6rem' }}>
          <span className="muted">Note (optional)</span>
          <input className="input" maxLength={500} value={note} placeholder="What are you testing?"
            onChange={(event) => setNote(event.target.value)} />
        </label>
        {policy && <p className="muted small">Lab policy: up to {formatDuration(policy.max_duration_minutes)} per reservation.</p>}
        {error && <div className="feedback error">{error}</div>}
        <div className="toolbar" style={{ marginTop: '0.8rem' }}>
          <button className="button" type="submit" disabled={busy || duration < 5}>
            {busy ? 'Working…' : kind === 'reserve' ? 'Reserve' : 'Join waitlist'}
          </button>
          <button className="button ghost" type="button" onClick={onClose} disabled={busy}>
            Cancel
          </button>
        </div>
      </form>
    </div>
  )
}

export default function Targets() {
  const auth = useAuth()
  const navigate = useNavigate()
  const [targets, setTargets] = useState<Target[]>([])
  const [mine, setMine] = useState<Reservation[]>([])
  const [policy, setPolicy] = useState<ReservationPolicy | null>(null)
  const [loading, setLoading] = useState(true)
  const [message, setMessage] = useState<{ kind: 'error' | 'info'; text: string } | null>(null)
  const [dialog, setDialog] = useState<Dialog>(null)
  const [query, setQuery] = useState('')
  const [stateFilter, setStateFilter] = useState('')
  const [busy, setBusy] = useState(false)
  const [sessions, setSessions] = useState<Session[]>([])
  const [powerState, setPowerState] = useState<Record<string, string>>({})
  const [detailPopover, setDetailPopover] = useState<{ targetId: string; left: number; top: number } | null>(null)

  async function refresh(quiet = false): Promise<void> {
    if (!quiet) setLoading(true)
    try {
      const [targetRows, reservationRows, sessionRows] = await Promise.all([
        listTargets(),
        listReservations({ status: 'active' }),
        listSessions(),
      ])
      setTargets(targetRows)
      setMine(reservationRows.filter((item) => item.user_id === auth.user?.username))
      setSessions(sessionRows.filter((item) => item.user_id === auth.user?.username && item.status === 'active'))
      void refreshPowerStates(
        targetRows,
        reservationRows.filter((item) => item.user_id === auth.user?.username),
        sessionRows.filter((item) => item.user_id === auth.user?.username && item.status === 'active'),
      )
    } catch (error) {
      setMessage({ kind: 'error', text: errorMessage(error) })
    } finally {
      setLoading(false)
    }
  }

  async function refreshPowerStates(
    targetRows: Target[],
    reservations: Reservation[],
    activeSessions: Session[],
  ): Promise<void> {
    const checks = targetRows.map(async (target) => {
      const reservation = reservations.find((item) => item.target_id === target.id)
      const capability = target.capabilities.find(
        (item) => item.enabled && (item.capability_type === 'power' || item.capability_type === 'reset'),
      )
      if (!reservation || !capability) return null
      let session = activeSessions.find(
        (item) => item.target_id === target.id && item.capability_id === capability.id,
      )
      let temporary = false
      try {
        if (!session) {
          session = await createSession(
            reservation.id,
            capability.capability_type,
            capability.id,
          )
          temporary = true
        }
        const result = await executeSessionOperation(session.id, 'status')
        return [target.id, String(result.data?.state || result.data?.power || 'unknown')] as const
      } catch {
        return [target.id, 'unknown'] as const
      } finally {
        if (temporary && session) await closeSession(session.id).catch(() => undefined)
      }
    })
    const values = (await Promise.all(checks)).filter(
      (item): item is readonly [string, string] => item !== null,
    )
    setPowerState(Object.fromEntries(values))
  }

  useEffect(() => {
    void refresh()
    getPolicy().then(setPolicy).catch(() => undefined)
    const timer = window.setInterval(() => void refresh(true), REFRESH_MS)
    return () => window.clearInterval(timer)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  const visible = useMemo(() => {
    const needle = query.trim().toLowerCase()
    return targets.filter((target) => {
      if (stateFilter && targetState(target) !== stateFilter) return false
      if (!needle) return true
      return [target.name, target.vendor, target.board_model, target.lab_name, target.location, target.description]
        .filter(Boolean)
        .some((value) => String(value).toLowerCase().includes(needle))
    })
  }, [targets, query, stateFilter])

  const stats = useMemo(() => {
    const count = (state: string) => targets.filter((target) => targetState(target) === state).length
    return { total: targets.length, available: count('available'), reserved: count('reserved'), maintenance: count('maintenance') }
  }, [targets])

  async function release(target: Target): Promise<void> {
    const reservation = mine.find((item) => item.target_id === target.id)
    if (!reservation) return
    setBusy(true)
    try {
      await releaseReservation(reservation.id)
      setMessage({ kind: 'info', text: `${target.name} released.` })
      await refresh(true)
    } catch (error) {
      setMessage({ kind: 'error', text: errorMessage(error) })
    } finally {
      setBusy(false)
    }
  }

  async function openCapability(target: Target, capability: TargetCapability): Promise<void> {
    const reservation = mine.find((item) => item.target_id === target.id)
    if (!reservation) return
    setBusy(true)
    try {
      const existing = sessions.find(
        (item) => item.target_id === target.id && item.capability_id === capability.id,
      )
      const session = existing || await createSession(
        reservation.id,
        capability.capability_type,
        capability.id,
      )
      navigate(`/sessions/${session.id}`)
    } catch (error) {
      setMessage({ kind: 'error', text: errorMessage(error) })
    } finally {
      setBusy(false)
    }
  }

  async function resetTarget(target: Target): Promise<void> {
    if (!window.confirm(`Power-cycle ${target.name}? This will interrupt the target.`)) return
    await executePowerOperation(target, 'reset')
  }

  async function setTargetPower(target: Target, turnOn: boolean): Promise<void> {
    const action = turnOn ? 'on' : 'off'
    if (!window.confirm(`Turn power ${action} for ${target.name}?`)) return
    await executePowerOperation(target, action)
  }

  async function executePowerOperation(
    target: Target,
    operation: 'on' | 'off' | 'reset',
  ): Promise<void> {
    const reservation = mine.find((item) => item.target_id === target.id)
    const capability = target.capabilities.find(
      (item) => item.enabled && (item.capability_type === 'power' || item.capability_type === 'reset'),
    )
    if (!reservation || !capability) return
    setBusy(true)
    try {
      const existing = sessions.find(
        (item) => item.target_id === target.id && item.capability_id === capability.id,
      )
      const session = existing || await createSession(
        reservation.id,
        capability.capability_type,
        capability.id,
      )
      await executeSessionOperation(session.id, operation)
      if (operation === 'on' || operation === 'off') {
        setPowerState((current) => ({ ...current, [target.id]: operation }))
      }
      setMessage({
        kind: 'info',
        text: operation === 'reset'
          ? `${target.name} reset requested.`
          : `${target.name} power turned ${operation}.`,
      })
      await refresh(true)
    } catch (error) {
      setMessage({ kind: 'error', text: errorMessage(error) })
    } finally {
      setBusy(false)
    }
  }

  function showTargetDetails(targetId: string, element: HTMLElement): void {
    const rect = element.getBoundingClientRect()
    const panelWidth = Math.min(360, window.innerWidth - 32)
    const gap = 12
    const left = rect.right + gap + panelWidth <= window.innerWidth - 16
      ? rect.right + gap
      : Math.max(16, rect.left - gap - panelWidth)
    const top = Math.max(16, Math.min(rect.top, window.innerHeight - 320))
    setDetailPopover({ targetId, left, top })
  }

  return (
    <div>
      <div className="page-head">
        <div>
          <h2 className="page-title">Targets</h2>
          <p className="muted">See who has which board, reserve hardware, or queue for a busy one.</p>
        </div>
        <button className="button" onClick={() => void refresh()} disabled={loading}>
          {loading ? 'Loading…' : 'Refresh'}
        </button>
      </div>

      {message && (
        <Toast kind={message.kind} text={message.text} onDismiss={() => setMessage(null)} />
      )}

      <div className="grid four" style={{ marginBottom: '0.9rem' }}>
        <div className="card stat"><div className="muted">Targets</div><h3>{stats.total}</h3></div>
        <div className="card stat"><div className="muted">Available</div><h3 className="ok">{stats.available}</h3></div>
        <div className="card stat"><div className="muted">Reserved</div><h3 className="warn">{stats.reserved}</h3></div>
        <div className="card stat"><div className="muted">Maintenance</div><h3>{stats.maintenance}</h3></div>
      </div>

      <div className="card filters">
        <input className="input" placeholder="Search name, model, lab, location…" aria-label="search targets"
          value={query} onChange={(event) => setQuery(event.target.value)} />
        <select className="select" aria-label="filter by state" value={stateFilter}
          onChange={(event) => setStateFilter(event.target.value)}>
          <option value="">Any state</option>
          <option value="available">Available</option>
          <option value="reserved">Reserved</option>
          <option value="maintenance">Maintenance</option>
        </select>
      </div>

      {!loading && visible.length === 0 && (
        <div className="card empty">{targets.length ? 'No targets match the filters.' : 'No targets yet. An admin can add them under Admin → Targets.'}</div>
      )}
      <div className="tile-grid">
        {visible.map((target) => {
          const state = targetState(target)
          const availability = target.availability
          const isMine = mine.some((item) => item.target_id === target.id)
          const hasPower = target.capabilities.some(
            (item) => item.enabled && (item.capability_type === 'power' || item.capability_type === 'reset'),
          )
          const details: [string, string | null | undefined][] = [
            ['Vendor', target.vendor],
            ['Model', target.board_model],
            ['Lab', target.lab_name],
            ['Location', target.location],
            ['Serial no.', target.serial_number],
          ]
          const status =
            state === 'maintenance' || state === 'retired'
              ? `${state === 'maintenance' ? 'In maintenance' : 'Retired'}${availability?.reason ? `: ${availability.reason}` : ''}`
              : availability?.reserved_by
                ? `${isMine ? 'You have it' : `Reserved by ${availability.reserved_by}`} until ${prettyTime(availability.reserved_until)} (${relativeTime(availability.reserved_until)})`
                : availability?.next_reservation_at
                  ? `Free now · next booking ${prettyTime(availability.next_reservation_at)} by ${availability.next_reserved_by}`
                  : 'Free'
          return (
            <article
              key={target.id}
              className={`tile ${state}`}
              aria-label={`target ${target.name}`}
              tabIndex={0}
              onMouseEnter={(event) => showTargetDetails(target.id, event.currentTarget)}
              onMouseLeave={() => setDetailPopover((current) => current?.targetId === target.id ? null : current)}
              onFocus={(event) => showTargetDetails(target.id, event.currentTarget)}
              onBlur={(event) => {
                if (!event.currentTarget.contains(event.relatedTarget)) {
                  setDetailPopover((current) => current?.targetId === target.id ? null : current)
                }
              }}
            >
              <header className="tile-head">
                <div>
                  <div className="target-name">{target.name}</div>
                  <div className="tile-availability">{status}</div>
                </div>
                <StateBadge state={state} />
              </header>

              <div className="tile-power">
                <span className="muted">Power</span>
                <strong className={`tile-power-state ${powerState[target.id] || 'unknown'}`}>
                  {!hasPower ? 'Not configured' :
                    powerState[target.id] === 'on' ? 'On' :
                    powerState[target.id] === 'off' ? 'Off' :
                      isMine ? 'Checking…' : 'Available after reserve'}
                </strong>
              </div>

              <aside
                className={`tile-details-panel ${detailPopover?.targetId === target.id ? 'open' : ''}`}
                role="tooltip"
                aria-hidden={detailPopover?.targetId !== target.id}
                style={detailPopover?.targetId === target.id
                  ? { left: detailPopover.left, top: detailPopover.top }
                  : undefined}
              >
                {target.description && <p className="muted small tile-desc">{target.description}</p>}
                <dl className="tile-details">
                  {details.filter(([, value]) => value).map(([label, value]) => (
                    <React.Fragment key={label}>
                      <dt>{label}</dt>
                      <dd>{value}</dd>
                    </React.Fragment>
                  ))}
                  {(target.teams || []).length > 0 && (
                    <>
                      <dt>Reserved for</dt>
                      <dd>{(target.teams || []).join(', ')}</dd>
                    </>
                  )}
                </dl>
                {(target.capabilities || []).filter((capability) => capability.enabled).map((capability) => (
                  <div key={capability.id} className="tile-capability-line">
                    <span>{capability.name}</span>
                    <span className="muted">{capabilityModeLabel(capability)}</span>
                  </div>
                ))}
              </aside>

              {auth.canOperate && (
                <footer className="tile-actions">
                  {state === 'available' && (
                    <button className="button" disabled={busy} onClick={() => setDialog({ kind: 'reserve', target })}>
                      Reserve
                    </button>
                  )}
                  {state === 'reserved' && !isMine && (
                    <button className="button ghost" disabled={busy} onClick={() => setDialog({ kind: 'waitlist', target })}>
                      Join waitlist
                    </button>
                  )}
                  {isMine && (
                    <>
                      {(target.capabilities || [])
                        .filter((capability) => capability.enabled &&
                          !['power', 'reset'].includes(capability.capability_type))
                        .map((capability) => (
                          <button
                            key={capability.id}
                            className="button"
                            disabled={busy}
                            onClick={() => void openCapability(target, capability)}
                          >
                            {capability.capability_type === 'serial' ? 'Console' :
                              capability.capability_type === 'tunnel' ? 'Connect' :
                                capability.name}
                          </button>
                        ))}
                      {(target.capabilities || []).some(
                        (capability) => capability.enabled &&
                          (capability.capability_type === 'power' || capability.capability_type === 'reset'),
                      ) && (
                        <>
                          <button
                            type="button"
                            role="switch"
                            aria-checked={powerState[target.id] === 'on'}
                            aria-label={`Power switch for ${target.name}`}
                            className={`power-toggle ${powerState[target.id] === 'on' ? 'on' : 'off'}`}
                            disabled={busy || !['on', 'off'].includes(powerState[target.id] || '')}
                            onClick={() => void setTargetPower(target, powerState[target.id] !== 'on')}
                          >
                            <span className="power-toggle-label">Power</span>
                            <span className="power-toggle-track" aria-hidden="true">
                              <span className="power-toggle-knob" />
                            </span>
                            <span className="power-toggle-state">
                              {powerState[target.id] === 'on' ? 'On' :
                                powerState[target.id] === 'off' ? 'Off' : '—'}
                            </span>
                          </button>
                          <button className="button power-action" disabled={busy} onClick={() => void resetTarget(target)}>
                            Reset
                          </button>
                        </>
                      )}
                      <button className="button secondary" disabled={busy} onClick={() => void release(target)}>
                        Release
                      </button>
                    </>
                  )}
                </footer>
              )}
            </article>
          )
        })}
      </div>

      {dialog && (
        <ReserveDialog
          dialog={dialog}
          policy={policy}
          onClose={() => setDialog(null)}
          onDone={(text) => {
            setDialog(null)
            setMessage({ kind: 'info', text })
            void refresh(true)
          }}
        />
      )}
    </div>
  )
}
