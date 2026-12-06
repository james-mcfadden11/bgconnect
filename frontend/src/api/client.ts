export interface GlucoseReading {
  id: string
  timestamp: string
  value_mgdl: number
  trend: string
}

export interface InsulinDose {
  id: string
  timestamp: string
  dose_type: 'bolus' | 'correction' | 'temp_basal'
  units: number
  duration_minutes: number | null
  metadata: Record<string, unknown>
}

export interface HeartRateReading {
  id: string
  timestamp: string
  bpm: number
}

// Fired when the backend says the session is missing or expired; App shows the login screen.
export const UNAUTHORIZED_EVENT = 'bgc:unauthorized'

async function readEnvelope<T>(res: Response): Promise<T> {
  if (res.status === 401) window.dispatchEvent(new Event(UNAUTHORIZED_EVENT))
  let json: { data: T; error: string | null }
  try {
    json = await res.json()
  } catch {
    throw new Error(`Request failed (HTTP ${res.status})`)
  }
  if (json.error) throw new Error(json.error)
  if (!res.ok) throw new Error(`Request failed (HTTP ${res.status})`)
  return json.data
}

async function apiFetch<T>(path: string, start: Date, end: Date): Promise<T[]> {
  const params = new URLSearchParams({
    start: start.toISOString(),
    end: end.toISOString(),
  })
  const res = await fetch(`${path}?${params}`)
  return readEnvelope<T[]>(res)
}

export async function fetchAuthStatus(): Promise<boolean> {
  const res = await fetch('/api/auth/me')
  const data = await readEnvelope<{ authenticated: boolean }>(res)
  return data.authenticated
}

export async function login(password: string): Promise<void> {
  const res = await fetch('/api/auth/login', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ password }),
  })
  // A 401 here means a wrong password, not an expired session, so don't fire the event.
  const json = await res.json().catch(() => null)
  if (!res.ok || json?.error) throw new Error(json?.error ?? `Login failed (HTTP ${res.status})`)
}

export async function logout(): Promise<void> {
  await fetch('/api/auth/logout', { method: 'POST' })
}

export const fetchGlucose = (start: Date, end: Date) =>
  apiFetch<GlucoseReading>('/api/glucose', start, end)

export const fetchInsulin = (start: Date, end: Date) =>
  apiFetch<InsulinDose>('/api/insulin', start, end)

export const fetchHeartRate = (start: Date, end: Date) =>
  apiFetch<HeartRateReading>('/api/heart-rate', start, end)

export type AnnotationCategory =
  | 'site_location'
  | 'exercise'
  | 'illness'
  | 'stress'
  | 'food'
  | 'other'

export interface AnnotationInput {
  timestamp: string // UTC ISO 8601
  category: AnnotationCategory
  value: string
  notes: string | null
}

export interface Annotation extends AnnotationInput {
  id: string
  user_id: string
  created_at: string
}

export const fetchAnnotations = (start: Date, end: Date) =>
  apiFetch<Annotation>('/api/annotations', start, end)

export async function createAnnotation(input: AnnotationInput): Promise<Annotation> {
  const res = await fetch('/api/annotations', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(input),
  })
  return readEnvelope<Annotation>(res)
}
