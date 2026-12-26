import { createContext, useContext, useEffect, useState, type ReactNode } from 'react'
import type { Login, Role } from './types'

type Session = Login & { expiresAt: number }
const key = 'dispatch:session'
const Context = createContext<{
  session: Session | null
  signIn: (login: Login) => void
  signOut: () => void
  expired: boolean
} | null>(null)

export const homes: Record<Role, string> = {
  CUSTOMER: '/', RESTAURANT: '/kitchen', DELIVERY_PARTNER: '/rider', ADMIN: '/operations',
}

export function SessionProvider({ children }: { children: ReactNode }) {
  const [session, setSession] = useState<Session | null>(() => {
    try {
      const value = JSON.parse(sessionStorage.getItem(key) ?? 'null') as Session | null
      return value && value.expiresAt > Date.now() ? value : null
    } catch { return null }
  })
  const [expired, setExpired] = useState(false)

  function signOut() {
    sessionStorage.removeItem(key)
    setSession(null)
  }

  function signIn(login: Login) {
    const value = { ...login, expiresAt: Date.now() + login.expires_in * 1000 }
    sessionStorage.setItem(key, JSON.stringify(value))
    setExpired(false)
    setSession(value)
  }

  useEffect(() => {
    if (!session) return
    function expire() { setExpired(true); signOut() }
    function unauthorized(event: Event) {
      if ((event as CustomEvent<string>).detail === session?.access_token) expire()
    }
    const timer = window.setTimeout(expire, Math.max(0, session.expiresAt - Date.now()))
    window.addEventListener('dispatch:expired', unauthorized)
    return () => { window.clearTimeout(timer); window.removeEventListener('dispatch:expired', unauthorized) }
  }, [session])

  return <Context.Provider value={{ session, signIn, signOut, expired }}>{children}</Context.Provider>
}

export function useSession() {
  const context = useContext(Context)
  if (!context) throw new Error('Session provider is missing')
  return context
}
