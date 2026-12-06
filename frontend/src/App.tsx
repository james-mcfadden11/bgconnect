import { useEffect, useState } from 'react'
import { fetchAuthStatus, logout, UNAUTHORIZED_EVENT } from './api/client'
import { Dashboard } from './pages/Dashboard'
import { LogAnnotation } from './pages/LogAnnotation'
import { Login } from './pages/Login'

type AuthState = 'checking' | 'in' | 'out' | 'error'

// Minimal hash routing: '#/log' is the annotation form, anything else the dashboard.
function useHash(): string {
  const [hash, setHash] = useState(window.location.hash)
  useEffect(() => {
    const onChange = () => setHash(window.location.hash)
    window.addEventListener('hashchange', onChange)
    return () => window.removeEventListener('hashchange', onChange)
  }, [])
  return hash
}

export default function App() {
  const hash = useHash()
  const [auth, setAuth] = useState<AuthState>('checking')

  useEffect(() => {
    fetchAuthStatus()
      .then((ok) => setAuth(ok ? 'in' : 'out'))
      .catch(() => setAuth('error'))

    const onUnauthorized = () => setAuth('out')
    window.addEventListener(UNAUTHORIZED_EVENT, onUnauthorized)
    return () => window.removeEventListener(UNAUTHORIZED_EVENT, onUnauthorized)
  }, [])

  async function handleLogout() {
    await logout()
    setAuth('out')
  }

  if (auth === 'checking') return null
  if (auth === 'error') {
    return <p style={{ fontFamily: 'system-ui, sans-serif', padding: 16, color: '#ef4444' }}>Can't reach the server.</p>
  }
  if (auth === 'out') return <Login onLoggedIn={() => setAuth('in')} />

  return hash === '#/log'
    ? <LogAnnotation onLogout={handleLogout} />
    : <Dashboard onLogout={handleLogout} />
}
