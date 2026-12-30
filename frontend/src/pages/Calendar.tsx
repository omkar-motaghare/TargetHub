import React, { useEffect, useMemo, useState } from 'react'

import Toast from '../components/Toast'
import { listTargets, reservationCalendar, waitlistOverview } from '../services/api'
import { useAuth } from '../services/auth'
import type { Reservation, Target, WaitlistOverviewTarget } from '../services/types'
import { errorMessage, prettyTime } from '../utils/ui'

const WINDOWS = [
  { label: 'Today', hours: 24 },
  { label: '3 days', hours: 72 },
  { label: 'Week', hours: 168 },
]

export default function Calendar() {
  const auth = useAuth()
  const [hours, setHours] = useState(24)
  const [targets, setTargets] = useState<Target[]>([])
  const [reservations, setReservations] = useState<Reservation[]>([])
  const [waitlist, setWaitlist] = useState<WaitlistOverviewTarget[]>([])
  const [message, setMessage] = useState<string | null>(null)
  const [waitlistLoading, setWaitlistLoading] = useState(false)
  const [waitlistError, setWaitlistError] = useState<string | null>(null)
  const [now] = useState(() => Date.now())

  const start = useMemo(() => {
    const value = new Date(now)
    value.setMinutes(0, 0, 0)
    return value.getTime() - 60 * 60_000
  }, [now])
  const end = start + hours * 60 * 60_000

  useEffect(() => {
    Promise.all([
      listTargets(),
      reservationCalendar({ from: new Date(start).toISOString(), to: new Date(end).toISOString() }),
    ])
      .then(([targetRows, reservationRows]) => {
        setTargets(targetRows)
        setReservations(reservationRows)
      })
      .catch((error) => setMessage(errorMessage(error)))
  }, [start, end])

  useEffect(() => {
    setWaitlistLoading(true)
    setWaitlistError(null)
    waitlistOverview()
      .then(setWaitlist)
      .catch((error) => setWaitlistError(errorMessage(error)))
      .finally(() => setWaitlistLoading(false))
  }, [])

  const ticks = useMemo(() => {
    const step = hours <= 24 ? 3 : hours <= 72 ? 12 : 24
    const values: number[] = []
    for (let at = start; at < end; at += step * 60 * 60_000) values.push(at)
    return values
  }, [start, end, hours])

  const position = (value: number) => `${Math.max(0, Math.min(100, ((value - start) / (end - start)) * 100))}%`

  return (
    <div>
      <div className="page-head">
        <div>
          <h2 className="page-title">Lab calendar</h2>
          <p className="muted">Everyone’s bookings, so you can plan without asking around.</p>
        </div>
        <div className="chip-row">
          {WINDOWS.map((item) => (
            <button key={item.hours} type="button" className={`chip ${hours === item.hours ? 'active' : ''}`} onClick={() => setHours(item.hours)}>
              {item.label}
            </button>
          ))}
        </div>
      </div>
      {message && <Toast kind="error" text={message} onDismiss={() => setMessage(null)} />}

      <div className="card timeline">
        <div className="timeline-row timeline-axis">
          <div className="timeline-label" />
          <div className="timeline-track">
            {ticks.map((tick) => (
              <span key={tick} className="timeline-tick" style={{ left: position(tick) }}>
                {new Date(tick).toLocaleString([], hours <= 24 ? { hour: '2-digit', minute: '2-digit' } : { weekday: 'short', hour: '2-digit' })}
              </span>
            ))}
            <span className="timeline-now" style={{ left: position(Date.now()) }} title="now" />
          </div>
        </div>
        {targets.map((target) => (
          <div className="timeline-row" key={target.id}>
            <div className="timeline-label" title={target.name}>{target.name}</div>
            <div className="timeline-track">
              {reservations
                .filter((reservation) => reservation.target_id === target.id)
                .map((reservation) => {
                  const from = new Date(reservation.starts_at).getTime()
                  const to = new Date(reservation.ends_at).getTime()
                  const left = Math.max(from, start)
                  const width = ((Math.min(to, end) - left) / (end - start)) * 100
                  const mine = reservation.user_id === auth.user?.username
                  return (
                    <span key={reservation.id} className={`timeline-bar ${mine ? 'mine' : ''}`}
                      style={{ left: position(left), width: `${Math.max(width, 0.8)}%` }}
                      title={`${reservation.user_id}: ${prettyTime(reservation.starts_at)} – ${prettyTime(reservation.ends_at)}${reservation.note ? ` · ${reservation.note}` : ''}`}>
                      {reservation.user_id}
                    </span>
                  )
                })}
              {target.status !== 'available' && <span className="timeline-blocked">{target.status}</span>}
            </div>
          </div>
        ))}
        {targets.length === 0 && <div className="muted">No targets.</div>}
      </div>

      <section className="card" style={{ marginTop: '1rem' }}>
        <div className="row-between" style={{ marginBottom: '0.5rem' }}>
          <h3 style={{ margin: 0 }}>Queued demand</h3>
          <button type="button" className="button ghost" onClick={() => {
            setWaitlistLoading(true)
            setWaitlistError(null)
            waitlistOverview()
              .then(setWaitlist)
              .catch((error) => setWaitlistError(errorMessage(error)))
              .finally(() => setWaitlistLoading(false))
          }}>
            Refresh
          </button>
        </div>
        {waitlistLoading && <p className="muted">Loading waitlist queues…</p>}
        {!waitlistLoading && waitlistError && (
          <div>
            <p className="muted">{waitlistError}</p>
            <button type="button" className="button secondary" onClick={() => {
              setWaitlistLoading(true)
              setWaitlistError(null)
              waitlistOverview()
                .then(setWaitlist)
                .catch((error) => setWaitlistError(errorMessage(error)))
                .finally(() => setWaitlistLoading(false))
            }}>
              Retry
            </button>
          </div>
        )}
        {!waitlistLoading && !waitlistError && waitlist.length === 0 && (
          <p className="muted">No users are currently waiting for targets.</p>
        )}
        {!waitlistLoading && !waitlistError && waitlist.length > 0 && (
          <div className="list" aria-label="waitlist overview">
            {waitlist.map((item) => (
              <article key={item.target_id} className="list-item stacked" aria-label={`waitlist ${item.target_name}`}>
                <div className="row-between">
                  <div>
                    <strong>{item.target_name}</strong>
                    <div className="muted small">
                      {item.current_owner
                        ? `currently reserved by ${item.current_owner}${item.current_reservation_ends_at ? ` until ${prettyTime(item.current_reservation_ends_at)}` : ''}`
                        : 'not currently reserved'}
                    </div>
                    <div className="muted small">
                      approximate availability: {item.estimated_available_at ? prettyTime(item.estimated_available_at) : 'pending'}
                      {` (${item.estimate_note})`}
                    </div>
                  </div>
                  <span className="badge">{item.queue.length} waiting</span>
                </div>
                <div className="table-wrap">
                  <table className="table">
                    <thead>
                      <tr><th>Pos</th><th>User</th><th>Duration</th><th>Queued</th><th>Status</th></tr>
                    </thead>
                    <tbody>
                      {item.queue.map((entry) => (
                        <tr key={entry.id}>
                          <td>{entry.position}</td>
                          <td>{entry.user_id}</td>
                          <td>{entry.duration_minutes} min</td>
                          <td>{prettyTime(entry.queued_at)}</td>
                          <td>{entry.status}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </article>
            ))}
          </div>
        )}
      </section>
    </div>
  )
}
