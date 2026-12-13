import { useEffect } from 'react'

type Props = {
  kind: 'error' | 'info' | 'success'
  text: string
  onDismiss: () => void
}

export default function Toast({ kind, text, onDismiss }: Props) {
  useEffect(() => {
    const timer = window.setTimeout(onDismiss, kind === 'error' ? 10_000 : 6_000)
    return () => window.clearTimeout(timer)
  }, [kind, onDismiss])

  return (
    <div className={`toast feedback ${kind}`} role={kind === 'error' ? 'alert' : 'status'}>
      <span>{text}</span>
      <button className="link-button" type="button" onClick={onDismiss} aria-label="Dismiss notification">
        ×
      </button>
    </div>
  )
}
