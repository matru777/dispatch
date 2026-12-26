import { StrictMode, useState, type FormEvent, type ReactNode } from 'react'
import { createRoot } from 'react-dom/client'
import { BrowserRouter, Link, Navigate, NavLink, Outlet, Route, Routes, useLocation, useNavigate } from 'react-router-dom'
import { ArrowRight, Bike, ClipboardList, Compass, LayoutDashboard, LogOut, ShoppingBag, Store } from 'lucide-react'
import { api, login, message } from './api'
import { CartPage, Explore, Menu, OrderDetail, OrderList } from './customer'
import { homes, SessionProvider, useSession } from './session'
import { Brand, Empty, Notice } from './ui'
import { Kitchen, Operations, Rider } from './workspaces'
import type { Role } from './types'
import './style.css'

const roleName: Record<Role, string> = {
  CUSTOMER: 'Customer', RESTAURANT: 'Restaurant', DELIVERY_PARTNER: 'Delivery partner', ADMIN: 'Admin',
}

function Shell() {
  const { session, signOut } = useSession()
  const role = session?.account.role ?? 'CUSTOMER'
  const navigate = useNavigate()
  return <div className={`shell ${role === 'CUSTOMER' ? '' : 'workspace-shell'}`}>
    <header className="topbar"><div className="topbar-inner">
      <Link to={homes[role]} aria-label="Dispatch home"><Brand /></Link>
      <nav className="top-nav" aria-label="Main navigation">
        {role === 'CUSTOMER' && <>
          <NavLink to="/" end><Compass size={16} /> Explore</NavLink>
          {session && <NavLink to="/orders"><ClipboardList size={16} /> Orders</NavLink>}
        </>}
        {role === 'RESTAURANT' && <NavLink to="/kitchen"><Store size={16} /> Kitchen</NavLink>}
        {role === 'DELIVERY_PARTNER' && <NavLink to="/rider"><Bike size={16} /> Deliveries</NavLink>}
        {role === 'ADMIN' && <NavLink to="/operations"><LayoutDashboard size={16} /> Operations</NavLink>}
      </nav>
      <div className="account-nav">
        {role === 'CUSTOMER' && session && <NavLink className="nav-cart" to="/cart"><ShoppingBag size={16} /> Cart</NavLink>}
        {session ? <>
          <span className="account-role">{roleName[role]}</span>
          <button className="button secondary logout" onClick={() => { signOut(); navigate('/login') }}><LogOut size={15} /> Sign out</button>
        </> : <Link className="button secondary" to="/login">Sign in <ArrowRight size={16} /></Link>}
      </div>
    </div></header>
    <main className="content"><Outlet /></main>
    <footer className="footer"><div><Brand /><span>Local ordering and delivery</span></div></footer>
  </div>
}

function Guard({ role, children }: { role: Role; children: ReactNode }) {
  const { session } = useSession()
  const location = useLocation()
  if (!session) return <Navigate to="/login" replace state={{ from: location.pathname }} />
  if (session.account.role !== role) return <Navigate to={homes[session.account.role]} replace />
  return children
}

function PublicBrowse({ children }: { children: ReactNode }) {
  const { session } = useSession()
  if (session && session.account.role !== 'CUSTOMER') return <Navigate to={homes[session.account.role]} replace />
  return children
}

function SignIn({ register = false }: { register?: boolean }) {
  const { session, signIn, expired } = useSession()
  const navigate = useNavigate()
  const location = useLocation()
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const values = new FormData(event.currentTarget)
    const email = String(values.get('email'))
    const password = String(values.get('password'))
    setBusy(true); setError('')
    try {
      if (register) await api('/auth/register', {
        method: 'POST', body: { name: values.get('name'), email, password },
      })
      const value = await login(email, password)
      const from = location.state?.from
      signIn(value)
      navigate(value.account.role === 'CUSTOMER' && typeof from === 'string' && /^\/(restaurants\/\d+|cart|orders(\/\d+)?)$/.test(from)
        ? from : homes[value.account.role], { replace: true })
    } catch (failure) { setError(message(failure)) }
    finally { setBusy(false) }
  }
  if (session) return <Navigate to={homes[session.account.role]} replace />
  return <div className="auth-grid">
    <div className="auth-art"><img src="/food/dal.jpg" alt="Golden samosas with chutney" /></div>
    <section className="panel auth-form">
      <h1>{register ? 'Create your account' : 'Welcome back'}</h1>
      <p className="muted">{register ? 'Sign up to order from Dispatch kitchens.' : 'Sign in to your Dispatch workspace.'}</p>
      {expired && !error && <Notice text="Your session expired. Sign in again to continue." />}
      {error && <Notice text={error} />}
      <form onSubmit={event => void submit(event)} className="stack">
        {register && <label className="field">Name<input name="name" autoComplete="name" required maxLength={150} /></label>}
        <label className="field">Email<input type="email" name="email" autoComplete="email" required /></label>
        <label className="field">Password<input type="password" name="password" autoComplete={register ? 'new-password' : 'current-password'} required minLength={register ? 12 : undefined} maxLength={128} />{register && <small>Use at least 12 characters.</small>}</label>
        <button className="button primary wide" disabled={busy}>{busy ? 'Please wait…' : register ? 'Create account' : 'Sign in'} <ArrowRight size={17} /></button>
      </form>
      <p className="auth-link">{register ? 'Already have an account?' : 'New to Dispatch?'} <Link to={register ? '/login' : '/register'}>{register ? 'Sign in' : 'Create a customer account'}</Link></p>
    </section>
  </div>
}

function App() {
  return <BrowserRouter><SessionProvider><Routes><Route element={<Shell />}>
    <Route index element={<PublicBrowse><Explore /></PublicBrowse>} />
    <Route path="restaurants/:id" element={<PublicBrowse><Menu /></PublicBrowse>} />
    <Route path="login" element={<SignIn key="login" />} />
    <Route path="register" element={<SignIn key="register" register />} />
    <Route path="cart" element={<Guard role="CUSTOMER"><CartPage /></Guard>} />
    <Route path="orders" element={<Guard role="CUSTOMER"><OrderList /></Guard>} />
    <Route path="orders/:id" element={<Guard role="CUSTOMER"><OrderDetail /></Guard>} />
    <Route path="kitchen" element={<Guard role="RESTAURANT"><Kitchen /></Guard>} />
    <Route path="rider" element={<Guard role="DELIVERY_PARTNER"><Rider /></Guard>} />
    <Route path="operations" element={<Guard role="ADMIN"><Operations /></Guard>} />
    <Route path="*" element={<Empty title="Page unavailable" description="This address does not match a Dispatch page."><Link className="button primary" to="/">Back to Dispatch</Link></Empty>} />
  </Route></Routes></SessionProvider></BrowserRouter>
}

createRoot(document.getElementById('root')!).render(<StrictMode><App /></StrictMode>)
