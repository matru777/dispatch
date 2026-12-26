import { afterEach, describe, expect, it, vi } from 'vitest'
import { api, clearPurchase, pendingPurchase } from './api'

afterEach(() => vi.unstubAllGlobals())

describe('checkout retries', () => {
  it('reuses the pending operation and scopes it to a single account', () => {
    const entries = new Map<string, string>()
    vi.stubGlobal('sessionStorage', {
      getItem: (key: string) => entries.get(key) ?? null,
      setItem: (key: string, value: string) => { entries.set(key, value) },
      removeItem: (key: string) => { entries.delete(key) },
    })
    const first = pendingPurchase('one', 'SUCCESS')
    expect(pendingPurchase('one', 'FAILURE')).toEqual(first)
    expect(pendingPurchase('two')).toBeNull()
    expect(pendingPurchase('two', 'SUCCESS')?.key).not.toBe(first?.key)
    clearPurchase('one')
    expect(pendingPurchase('one', 'FAILURE')?.key).not.toBe(first?.key)
  })
})

describe('API client', () => {
  it('uses same-origin requests, sends credentials and preserves a simulated decline', async () => {
    const fetcher = vi.fn().mockResolvedValue(new Response('{"order":null}', { status: 402 }))
    vi.stubGlobal('fetch', fetcher)
    const result = await api('/customers/4/cart/checkout', {
      token: 'fixture', method: 'POST', key: 'retry-key', body: { payment_outcome: 'FAILURE' }, accept: [402],
    })
    expect(result).toEqual({ order: null })
    expect(fetcher.mock.calls[0][0]).toBe('/api/customers/4/cart/checkout')
    expect(fetcher.mock.calls[0][1]).toMatchObject({
      credentials: 'same-origin', headers: { Authorization: 'Bearer fixture', 'Idempotency-Key': 'retry-key' },
    })
  })

  it('reports authorization conflicts and notifies the matching session of expiration', async () => {
    const fetcher = vi.fn().mockResolvedValueOnce(new Response('{"detail":"Cart is empty"}', { status: 409 }))
      .mockResolvedValueOnce(new Response('{"detail":"Invalid or missing access token"}', { status: 401 }))
    vi.stubGlobal('fetch', fetcher)
    const window = new EventTarget()
    const listener = vi.fn()
    window.addEventListener('dispatch:expired', listener)
    vi.stubGlobal('window', window)
    await expect(api('/cart')).rejects.toMatchObject({ status: 409, message: 'Cart is empty' })
    await expect(api('/orders', { token: 'expired' })).rejects.toMatchObject({ status: 401 })
    expect(listener.mock.calls[0][0].detail).toBe('expired')
  })
})
