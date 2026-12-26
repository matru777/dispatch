import type { Login, OrderStatus, Outcome } from './types'

export class ApiError extends Error {
  constructor(public status: number, message: string) { super(message) }
}

interface Options {
  token?: string
  method?: string
  body?: object
  key?: string
  signal?: AbortSignal
  accept?: number[]
}

export async function api<T>(path: string, options: Options = {}): Promise<T> {
  const headers: Record<string, string> = {}
  if (options.token) headers.Authorization = `Bearer ${options.token}`
  if (options.body) headers['Content-Type'] = 'application/json'
  if (options.key) headers['Idempotency-Key'] = options.key
  const response = await fetch(`/api${path}`, {
    method: options.method, headers, signal: options.signal, credentials: 'same-origin',
    body: options.body ? JSON.stringify(options.body) : undefined,
  })
  const body = response.status === 204 ? undefined : await response.json().catch(() => undefined)
  if (!response.ok && !options.accept?.includes(response.status)) {
    if (response.status === 401 && options.token) window.dispatchEvent(new CustomEvent('dispatch:expired', { detail: options.token }))
    const detail = body?.detail
    throw new ApiError(response.status, typeof detail === 'string' ? detail
      : Array.isArray(detail) ? detail.map(item => item.msg).join('. ')
      : `The request could not be completed (${response.status}).`)
  }
  return body as T
}

export const login = (email: string, password: string) =>
  api<Login>('/auth/login', { method: 'POST', body: { email, password } })

export function changeStatus(token: string, id: number, before: OrderStatus, status: OrderStatus) {
  return api(`/orders/${id}/status`, { token, method: 'PATCH', body: { expected_status: before, status } })
}

export interface Purchase { key: string; outcome: Outcome }

export function pendingPurchase(account: string, outcome?: Outcome): Purchase | null {
  const key = `dispatch:checkout:${account}`
  const saved = sessionStorage.getItem(key)
  if (saved) return JSON.parse(saved) as Purchase
  if (!outcome) return null
  const purchase = { key: crypto.randomUUID(), outcome }
  sessionStorage.setItem(key, JSON.stringify(purchase))
  return purchase
}

export function clearPurchase(account: string) {
  sessionStorage.removeItem(`dispatch:checkout:${account}`)
}

export const message = (error: unknown) => error instanceof Error ? error.message : 'Something went wrong.'
