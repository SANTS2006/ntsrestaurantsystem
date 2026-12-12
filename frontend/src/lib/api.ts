import { ADMIN_BASE, API_BASE, API_ORIGIN, STORAGE_SCOPE, TENANT_BASE } from './config'

export class ApiError extends Error {
  status: number
  code: string
  details: unknown
  constructor(status: number, code: string, message: string, details: unknown = null) {
    super(message)
    this.status = status
    this.code = code
    this.details = details
  }
  /** Flatten DRF field errors ({field: ["msg"]}) into a field -> message map for forms. */
  fieldErrors(): Record<string, string> {
    const out: Record<string, string> = {}
    if (this.details && typeof this.details === 'object') {
      for (const [k, v] of Object.entries(this.details as Record<string, unknown>)) {
        out[k] = Array.isArray(v) ? String(v[0]) : String(v)
      }
    }
    return out
  }
}

// Tokens live in sessionStorage (cleared when the tab closes), or in localStorage when the person ticked "Remember me".
// The key includes the restaurant path so one restaurant's session is never offered to another. The backend, not the token, decides roles.
const KEY = `nts.tokens${STORAGE_SCOPE}`
type Tokens = { access: string; refresh: string }

function read(store: Storage): Tokens | null {
  try {
    return JSON.parse(store.getItem(KEY) ?? 'null')
  } catch {
    return null
  }
}

export const tokenStore = {
  get(): Tokens | null {
    try {
      return read(sessionStorage) ?? read(localStorage)
    } catch {
      return null
    }
  },
  /** `remember` chooses where to keep the session; when omitted (token refresh) the current choice is kept. */
  set(t: Tokens | null, remember?: boolean) {
    try {
      const persist = remember ?? read(localStorage) !== null
      sessionStorage.removeItem(KEY)
      localStorage.removeItem(KEY)
      if (t) (persist ? localStorage : sessionStorage).setItem(KEY, JSON.stringify(t))
    } catch {
      /* storage unavailable: session will not persist */
    }
  },
}

let refreshing: Promise<boolean> | null = null

async function refreshTokens(): Promise<boolean> {
  const t = tokenStore.get()
  if (!t) return false
  refreshing ??= fetch(`${API_BASE}/api/v1/auth/token/refresh/`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ refresh: t.refresh }),
  })
    .then(async (r) => {
      if (!r.ok) return false
      const body = await r.json()
      tokenStore.set({ access: body.data.access, refresh: body.data.refresh ?? t.refresh })
      return true
    })
    .catch(() => false)
    .finally(() => {
      refreshing = null
    })
  return refreshing
}

type Opts = { method?: string; body?: unknown; params?: Record<string, string | number | undefined>; auth?: boolean; headers?: Record<string, string> }

export async function api<T = unknown>(path: string, opts: Opts = {}, retry = true): Promise<T> {
  const url = new URL(`${API_ORIGIN}${TENANT_BASE}/api/v1${path}`)
  for (const [k, v] of Object.entries(opts.params ?? {})) if (v !== undefined && v !== '') url.searchParams.set(k, String(v))
  const headers: Record<string, string> = { ...(opts.headers ?? {}) }
  const isForm = opts.body instanceof FormData
  if (opts.body !== undefined && !isForm) headers['Content-Type'] = 'application/json'
  const tokens = tokenStore.get()
  if (opts.auth !== false && tokens) headers.Authorization = `Bearer ${tokens.access}`

  let res: Response
  try {
    res = await fetch(url, {
      method: opts.method ?? (opts.body !== undefined ? 'POST' : 'GET'),
      headers,
      body: opts.body === undefined ? undefined : isForm ? (opts.body as FormData) : JSON.stringify(opts.body),
    })
  } catch {
    throw new ApiError(0, 'network', 'Cannot reach the server. Check your connection and try again.')
  }
  if (res.status === 401 && retry && tokens && opts.auth !== false && (await refreshTokens())) {
    return api<T>(path, opts, false)
  }
  if (ADMIN_BASE && res.status === 404 && res.headers.get('X-Platform-Access') === 'invalid') {
    tokenStore.set(null) // the secret address was revoked or expired (logout, timeout): back to the public site
    window.location.replace('/')
    return new Promise<T>(() => undefined)
  }
  if (res.status === 204) return undefined as T
  const body = await res.json().catch(() => null)
  if (!res.ok || !body?.success) {
    if (res.status === 401 && tokens) tokenStore.set(null)
    const e = body?.error
    throw new ApiError(res.status, e?.code ?? 'error', e?.message ?? 'Something went wrong.', e?.details ?? null)
  }
  return body.data as T
}

export type Page<T> = { count: number; next: string | null; previous: string | null; results: T[] }

/** Download a protected file (e.g. a PDF receipt) using the bearer token. */
export async function downloadFile(path: string, filename: string): Promise<void> {
  const t = tokenStore.get()
  const res = await fetch(`${API_BASE}/api/v1${path}`, { headers: t ? { Authorization: `Bearer ${t.access}` } : {} })
  if (!res.ok) throw new ApiError(res.status, 'download', 'Download failed.')
  const url = URL.createObjectURL(await res.blob())
  const a = document.createElement('a')
  a.href = url
  a.download = filename
  a.click()
  URL.revokeObjectURL(url)
}
