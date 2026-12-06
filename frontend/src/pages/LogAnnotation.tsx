import { useEffect, useState } from 'react'
import { createAnnotation, fetchAnnotations } from '../api/client'
import type { Annotation, AnnotationCategory } from '../api/client'

const CATEGORIES: { key: AnnotationCategory; label: string }[] = [
  { key: 'site_location', label: 'Site' },
  { key: 'exercise', label: 'Exercise' },
  { key: 'illness', label: 'Illness' },
  { key: 'stress', label: 'Stress' },
  { key: 'food', label: 'Food' },
  { key: 'other', label: 'Other' },
]

// Stored values are the keys. Changing a key later leaves older rows with the old key.
const SITES: { key: string; label: string }[] = [
  { key: 'abdomen_left', label: 'Abdomen L' },
  { key: 'abdomen_right', label: 'Abdomen R' },
  { key: 'thigh_left', label: 'Thigh L' },
  { key: 'thigh_right', label: 'Thigh R' },
  { key: 'arm_left', label: 'Arm L' },
  { key: 'arm_right', label: 'Arm R' },
  { key: 'buttock_left', label: 'Buttock L' },
  { key: 'buttock_right', label: 'Buttock R' },
]

const RECENT_DAYS = 14

// <input type="datetime-local"> works in local time with no zone: 'YYYY-MM-DDTHH:mm'.
function toLocalInput(d: Date): string {
  const pad = (n: number) => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}`
}

function categoryLabel(key: string): string {
  return CATEGORIES.find((c) => c.key === key)?.label ?? key
}

function valueLabel(a: Annotation): string {
  if (a.category === 'site_location') {
    return SITES.find((s) => s.key === a.value)?.label ?? a.value
  }
  return a.value
}

interface Props {
  onLogout: () => void
}

export function LogAnnotation({ onLogout }: Props) {
  const [category, setCategory] = useState<AnnotationCategory>('site_location')
  const [site, setSite] = useState<string | null>(null)
  const [text, setText] = useState('')
  const [notes, setNotes] = useState('')
  const [when, setWhen] = useState(() => toLocalInput(new Date()))
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [savedMsg, setSavedMsg] = useState<string | null>(null)
  const [recent, setRecent] = useState<Annotation[]>([])
  const [recentError, setRecentError] = useState<string | null>(null)

  function loadRecent() {
    const end = new Date()
    const start = new Date(end.getTime() - RECENT_DAYS * 24 * 60 * 60 * 1000)
    // Include entries timestamped a little in the future (clock skew, typos).
    end.setHours(end.getHours() + 24)
    fetchAnnotations(start, end)
      .then((rows) => {
        setRecent(rows)
        setRecentError(null)
      })
      .catch((err: Error) => setRecentError(err.message))
  }

  useEffect(loadRecent, [])

  const value = category === 'site_location' ? site : text.trim()
  const canSave = !!value && !!when && !saving

  async function handleSave() {
    if (!value) return
    setSaving(true)
    setError(null)
    setSavedMsg(null)
    try {
      const saved = await createAnnotation({
        timestamp: new Date(when).toISOString(),
        category,
        value,
        notes: notes.trim() || null,
      })
      setSavedMsg(`Saved: ${categoryLabel(saved.category)} · ${valueLabel(saved)}`)
      setSite(null)
      setText('')
      setNotes('')
      setWhen(toLocalInput(new Date()))
      loadRecent()
    } catch (err) {
      setError((err as Error).message)
    } finally {
      setSaving(false)
    }
  }

  return (
    <div style={page}>
      <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', marginBottom: 20 }}>
        <h1 style={{ margin: 0, fontSize: 20, fontWeight: 700, color: '#111827' }}>Log</h1>
        <div style={{ display: 'flex', alignItems: 'center', gap: 16 }}>
          <a href="#/" style={{ fontSize: 14, color: '#2563eb', textDecoration: 'none' }}>Dashboard</a>
          <button
            type="button"
            onClick={onLogout}
            style={{ background: 'none', border: 'none', padding: 0, fontSize: 14, color: '#6b7280', cursor: 'pointer' }}
          >
            Log out
          </button>
        </div>
      </div>

      <Label>Category</Label>
      <div style={grid3}>
        {CATEGORIES.map((c) => (
          <Chip
            key={c.key}
            selected={category === c.key}
            onClick={() => {
              setCategory(c.key)
              setSavedMsg(null)
            }}
          >
            {c.label}
          </Chip>
        ))}
      </div>

      {category === 'site_location' ? (
        <>
          <Label>Site location</Label>
          <div style={grid2}>
            {SITES.map((s) => (
              <Chip key={s.key} selected={site === s.key} onClick={() => setSite(s.key)}>
                {s.label}
              </Chip>
            ))}
          </div>
        </>
      ) : (
        <>
          <Label>What</Label>
          <input
            type="text"
            value={text}
            onChange={(e) => setText(e.target.value)}
            placeholder={category === 'exercise' ? 'e.g. 45 min run' : ''}
            style={field}
          />
        </>
      )}

      <Label>When</Label>
      <div style={{ display: 'flex', gap: 8 }}>
        <input
          type="datetime-local"
          value={when}
          onChange={(e) => setWhen(e.target.value)}
          style={{ ...field, flex: 1 }}
        />
        <button type="button" onClick={() => setWhen(toLocalInput(new Date()))} style={smallBtn}>
          Now
        </button>
      </div>

      <Label>Notes (optional)</Label>
      <textarea
        value={notes}
        onChange={(e) => setNotes(e.target.value)}
        rows={2}
        style={{ ...field, resize: 'vertical' }}
      />

      <button
        type="button"
        onClick={handleSave}
        disabled={!canSave}
        style={{ ...saveBtn, opacity: canSave ? 1 : 0.4 }}
      >
        {saving ? 'Saving…' : 'Save'}
      </button>

      {savedMsg && <p style={{ color: '#059669', fontSize: 14, margin: '12px 0 0' }}>{savedMsg}</p>}
      {error && <p style={{ color: '#ef4444', fontSize: 14, margin: '12px 0 0' }}>Error: {error}</p>}

      <h2 style={{ fontSize: 15, fontWeight: 600, color: '#374151', margin: '32px 0 8px' }}>
        Last {RECENT_DAYS} days
      </h2>
      {recentError && <p style={{ color: '#ef4444', fontSize: 14 }}>Error: {recentError}</p>}
      {!recentError && recent.length === 0 && <p style={{ color: '#9ca3af', fontSize: 14 }}>Nothing logged yet.</p>}
      <ul style={{ listStyle: 'none', padding: 0, margin: 0 }}>
        {recent.map((a) => (
          <li key={a.id} style={{ padding: '10px 0', borderBottom: '1px solid #f3f4f6', fontSize: 14 }}>
            <div style={{ color: '#111827' }}>
              <strong>{categoryLabel(a.category)}</strong> · {valueLabel(a)}
            </div>
            <div style={{ color: '#6b7280', fontSize: 13 }}>
              {new Date(a.timestamp).toLocaleString([], {
                weekday: 'short', month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit',
              })}
              {a.notes && ` · ${a.notes}`}
            </div>
          </li>
        ))}
      </ul>
    </div>
  )
}

function Label({ children }: { children: React.ReactNode }) {
  return <div style={{ fontSize: 13, fontWeight: 600, color: '#6b7280', margin: '18px 0 8px' }}>{children}</div>
}

function Chip({ selected, onClick, children }: { selected: boolean; onClick: () => void; children: React.ReactNode }) {
  return (
    <button
      type="button"
      onClick={onClick}
      aria-pressed={selected}
      style={{
        padding: '12px 8px',
        borderRadius: 8,
        border: selected ? '2px solid #2563eb' : '1px solid #d1d5db',
        background: selected ? '#eff6ff' : 'white',
        color: selected ? '#1d4ed8' : '#374151',
        fontSize: 15,
        fontWeight: selected ? 600 : 400,
        cursor: 'pointer',
      }}
    >
      {children}
    </button>
  )
}

const page: React.CSSProperties = {
  fontFamily: 'system-ui, -apple-system, sans-serif',
  padding: 16,
  maxWidth: 480,
  margin: '0 auto',
}

const grid3: React.CSSProperties = { display: 'grid', gridTemplateColumns: 'repeat(3, 1fr)', gap: 8 }
const grid2: React.CSSProperties = { display: 'grid', gridTemplateColumns: 'repeat(2, 1fr)', gap: 8 }

// 16px font keeps iOS Safari from zooming in when a field is focused.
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

const smallBtn: React.CSSProperties = {
  padding: '0 14px',
  border: '1px solid #d1d5db',
  borderRadius: 8,
  background: 'white',
  color: '#374151',
  fontSize: 15,
  cursor: 'pointer',
}

const saveBtn: React.CSSProperties = {
  width: '100%',
  marginTop: 24,
  padding: '14px',
  border: 'none',
  borderRadius: 8,
  background: '#2563eb',
  color: 'white',
  fontSize: 16,
  fontWeight: 600,
  cursor: 'pointer',
}
