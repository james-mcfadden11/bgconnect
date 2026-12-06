import { useState } from 'react'
import { login } from '../api/client'

interface Props {
  onLoggedIn: () => void
}

export function Login({ onLoggedIn }: Props) {
  const [password, setPassword] = useState('')
  const [submitting, setSubmitting] = useState(false)
  const [error, setError] = useState<string | null>(null)

  async function handleSubmit(e: React.FormEvent) {
    e.preventDefault()
    if (!password) return
    setSubmitting(true)
    setError(null)
    try {
      await login(password)
      setPassword('')
      onLoggedIn()
    } catch (err) {
      setError((err as Error).message)
    } finally {
      setSubmitting(false)
    }
  }

  return (
    <div style={page}>
      <h1 style={{ margin: '0 0 24px', fontSize: 22, fontWeight: 700, color: '#111827' }}>BGConnect</h1>
      <form onSubmit={handleSubmit}>
        {/* Hidden username lets password managers save and fill this login. */}
        <input type="text" name="username" autoComplete="username" value="bgconnect" readOnly hidden />
        <label htmlFor="password" style={{ display: 'block', fontSize: 13, fontWeight: 600, color: '#6b7280', marginBottom: 8 }}>
          Password
        </label>
        <input
          id="password"
          type="password"
          autoComplete="current-password"
          autoFocus
          value={password}
          onChange={(e) => setPassword(e.target.value)}
          style={field}
        />
        <button
          type="submit"
          disabled={!password || submitting}
          style={{ ...button, opacity: !password || submitting ? 0.4 : 1 }}
        >
          {submitting ? 'Logging in…' : 'Log in'}
        </button>
        {error && <p style={{ color: '#ef4444', fontSize: 14, margin: '12px 0 0' }}>{error}</p>}
      </form>
    </div>
  )
}

const page: React.CSSProperties = {
  fontFamily: 'system-ui, -apple-system, sans-serif',
  padding: '48px 16px',
  maxWidth: 360,
  margin: '0 auto',
}

// 16px font keeps iOS Safari from zooming in when the field is focused.
const field: React.CSSProperties = {
  width: '100%',
  boxSizing: 'border-box',
  padding: '10px 12px',
  border: '1px solid #d1d5db',
  borderRadius: 8,
  fontSize: 16,
  fontFamily: 'inherit',
  color: '#111827',
}

const button: React.CSSProperties = {
  width: '100%',
  marginTop: 16,
  padding: 14,
  border: 'none',
  borderRadius: 8,
  background: '#2563eb',
  color: 'white',
  fontSize: 16,
  fontWeight: 600,
  cursor: 'pointer',
}
