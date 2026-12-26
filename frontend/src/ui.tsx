import { useCallback, useEffect, useState, type ReactNode } from 'react'
import { Link } from 'react-router-dom'
import { ArrowLeft, CircleAlert, CookingPot, PackageOpen } from 'lucide-react'
import { api, message } from './api'
import type { OrderStatus } from './types'

const currency = new Intl.NumberFormat('en-IN', { style: 'currency', currency: 'INR', maximumFractionDigits: 2 })
export const money = (value: number) => currency.format(value / 100)
export const timeLabel = (iso: string) => new Date(iso).toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' })
export const titleCase = (value: string) => value.toLowerCase().replaceAll('_', ' ').replace(/^./, letter => letter.toUpperCase())

export function Brand() {
  return <span className="brand"><span className="brand-icon"><CookingPot size={21} /></span>dispatch<span>.</span></span>
}

export function Badge({ value }: { value: string }) {
  return <span className={`badge badge-${value.toLowerCase()}`}><i />{titleCase(value)}</span>
}

export function Notice({ text, success = false }: { text: string; success?: boolean }) {
  return <div role={success ? 'status' : 'alert'} className={`notice ${success ? 'success' : ''}`}><CircleAlert size={17} />{text}</div>
}

export function Empty({ title, description, children }: { title: string; description: string; children?: ReactNode }) {
  return <section className="empty"><PackageOpen size={30} /><h2>{title}</h2><p>{description}</p>{children}</section>
}

export function Back({ to, children }: { to: string; children: ReactNode }) {
  return <Link className="back" to={to}><ArrowLeft size={16} />{children}</Link>
}

export function useResource<T>(path: string | null, token?: string, interval = 0) {
  const [version, setVersion] = useState(0)
  const refresh = useCallback(() => setVersion(value => value + 1), [])
  const [data, setData] = useState<{ path: string; token?: string; value: T }>()
  const [error, setError] = useState('')
  useEffect(() => {
    if (!path) return
    const controller = new AbortController()
    let timer: number | undefined
    async function load() {
      try {
        const value = await api<T>(path!, { token, signal: controller.signal })
        if (!controller.signal.aborted) { setData({ path: path!, token, value }); setError('') }
      } catch (failure) {
        if (!controller.signal.aborted) setError(message(failure))
      } finally {
        if (interval && !controller.signal.aborted) timer = window.setTimeout(load, interval)
      }
    }
    void load()
    return () => { controller.abort(); window.clearTimeout(timer) }
  }, [path, token, interval, version])
  const value = data?.path === path && data.token === token ? data.value : undefined
  return { data: value, error, loading: !!path && value === undefined && !error, refresh }
}

export const lifecycle: OrderStatus[] = ['PLACED', 'ACCEPTED', 'PREPARING', 'READY', 'OUT_FOR_DELIVERY', 'DELIVERED']
