// Anonymous per-browser workspace session.
//
// The browser asks the server for a client id and the token that signs it (GET /api/v1/session)
// and sends both with every request. The id alone proves nothing - the signature does - so one
// browser cannot read another browser's history or saved schemas by guessing its id.

export interface Session {
  client_id: string
  token: string
}

const KEY = 'sqld.session'
let pending: Promise<Session> | null = null

function read(): Session | null {
  try {
    const raw = localStorage.getItem(KEY)
    if (!raw) return null
    const parsed = JSON.parse(raw) as Partial<Session>
    if (typeof parsed?.client_id === 'string' && /^[A-Za-z0-9_-]{8,64}$/.test(parsed.client_id) && typeof parsed?.token === 'string' && parsed.token) {
      return { client_id: parsed.client_id, token: parsed.token }
    }
  } catch {
    // a broken entry is simply ignored
  }
  return null
}

function write(session: Session) {
  try {
    localStorage.setItem(KEY, JSON.stringify(session))
  } catch {
    // private mode: the session stays in memory only
  }
}

function generate(): string {
  if (typeof crypto !== 'undefined' && 'randomUUID' in crypto) return crypto.randomUUID()
  return Array.from({ length: 32 }, () => Math.floor(Math.random() * 16).toString(16)).join('')
}

/** The signed session of this browser. Anonymous (token-less) when the server is unreachable. */
export function getSession(): Promise<Session> {
  if (!pending) {
    pending = (async () => {
      const stored = read()
      if (stored) return stored
      try {
        const res = await fetch('/api/v1/session', { headers: { Accept: 'application/json' } })
        if (res.ok) {
          const data = (await res.json()) as Partial<Session>
          if (typeof data?.client_id === 'string' && typeof data?.token === 'string' && data.token) {
            const session = { client_id: data.client_id, token: data.token }
            write(session)
            return session
          }
        }
      } catch {
        // offline or the API is down: continue anonymously, the app still diagnoses queries
      }
      return { client_id: generate(), token: '' }
    })()
  }
  return pending
}

/** Drops the cached session (the server rejected its signature) and fetches a new one. */
export async function renewSession(): Promise<Session> {
  try {
    localStorage.removeItem(KEY)
  } catch {
    // ignore
  }
  pending = null
  return getSession()
}
