import { useEffect, useRef, useState, type FormEvent, type ReactNode } from 'react'
import { Activity, Bike, ClipboardList, MapPin, PackageCheck, RefreshCw, Store } from 'lucide-react'
import { api, changeStatus, message } from './api'
import { useSession } from './session'
import { DeliveryMap } from './tracking'
import { Badge, Empty, money, Notice, timeLabel, useResource } from './ui'
import type { OrderStatus, Partner, Point, Restaurant, WorkspaceOrder } from './types'

function Overview({ title, text, children }: { title: string; text: string; children?: ReactNode }) {
  return <header className="workspace-heading"><div><h1>{title}</h1><p>{text}</p></div>{children}</header>
}

function Stat({ icon, label, value }: { icon: ReactNode; label: string; value: number }) {
  return <div className="stat"><span className="stat-icon">{icon}</span><div><p>{label}</p><strong>{value}</strong></div></div>
}

function OrderCard({ order, children }: { order: WorkspaceOrder; children?: ReactNode }) {
  return <article className="panel workspace-order">
    <div className="order-head"><div><h3>Order #{order.id}</h3><p>{order.restaurant_name} · {timeLabel(order.created_at)}</p></div><Badge value={order.status} /></div>
    <div className="order-items">
      {order.items.map(item => <div className="summary-line" key={item.menu_item_id}><span>{item.quantity} × {item.name}</span><strong>{money(item.quantity * item.unit_price_paise)}</strong></div>)}
      <div className="summary-line total"><span>Order total</span><strong>{money(order.total_price_paise)}</strong></div>
    </div>
    {order.partner_name && <p className="assignment-label"><Bike size={17} /> {order.partner_name}{order.completed_at ? ' · Delivery completed' : ' · Assigned rider'}</p>}
    {children && <div className="order-actions">{children}</div>}
  </article>
}

const nextKitchen: Partial<Record<OrderStatus, { status: OrderStatus; label: string }>> = {
  PLACED: { status: 'ACCEPTED', label: 'Accept order' },
  ACCEPTED: { status: 'PREPARING', label: 'Start preparing' },
  PREPARING: { status: 'READY', label: 'Mark ready' },
}
const finished = (order: WorkspaceOrder) => order.status === 'DELIVERED' || order.status === 'CANCELLED'

export function Kitchen() {
  const { session } = useSession()
  const token = session!.access_token
  const kitchen = useResource<Restaurant>(`/restaurants/${session!.account.restaurant_id}`)
  const orders = useResource<WorkspaceOrder[]>('/restaurant/orders', token, 4000)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState<number>()
  const [past, setPast] = useState(false)
  async function transition(order: WorkspaceOrder, status: OrderStatus) {
    setError(''); setBusy(order.id)
    try { await changeStatus(token, order.id, order.status, status) }
    catch (failure) { setError(message(failure)) }
    finally { orders.refresh(); setBusy(undefined) }
  }
  const list = orders.data ?? []
  const active = list.filter(order => !finished(order))
  const visible = past ? list.filter(finished) : active
  return <>
    <Overview title={kitchen.data?.name ?? 'Kitchen workspace'} text="Manage incoming orders and coordinate rider handoffs.">
      <button className="button secondary" onClick={orders.refresh}><RefreshCw size={16} /> Refresh</button>
    </Overview>
    <div className="stats"><Stat icon={<ClipboardList size={20} />} label="New orders" value={list.filter(order => order.status === 'PLACED').length} />
      <Stat icon={<Store size={20} />} label="In the kitchen" value={list.filter(order => ['ACCEPTED', 'PREPARING'].includes(order.status)).length} />
      <Stat icon={<Bike size={20} />} label="Ready for pickup" value={list.filter(order => order.status === 'READY').length} /></div>
    <div className="section-head"><h2>Order queue</h2><div className="chips switch"><button aria-pressed={!past} onClick={() => setPast(false)} className={!past ? 'selected' : ''}>Active</button><button aria-pressed={past} onClick={() => setPast(true)} className={past ? 'selected' : ''}>Past</button></div></div>
    {(error || orders.error) && <Notice text={error || orders.error} />}
    {orders.loading ? <p role="status">Loading orders…</p> : visible.length === 0 && <Empty title={past ? 'No past orders' : 'No active orders'} description={past ? 'Completed and cancelled orders will appear here.' : 'New orders will appear here automatically.'} />}
    <div className="workspace-grid">{visible.map(order => {
      const step = nextKitchen[order.status]
      const cancellable = order.status === 'PLACED' || order.status === 'ACCEPTED'
      return <OrderCard key={order.id} order={order}>{step && <button disabled={busy !== undefined} className="button primary" onClick={() => void transition(order, step.status)}>{step.label}</button>}
        {cancellable && <button disabled={busy !== undefined} className="button secondary" onClick={() => void transition(order, 'CANCELLED')}>Cancel</button>}
        {order.status === 'READY' && !order.partner_name && <span className="muted">Waiting for rider assignment</span>}
      </OrderCard>
    })}</div>
  </>
}

export function Rider() {
  const { session } = useSession()
  const token = session!.access_token
  const id = session!.account.delivery_partner_id
  const profile = useResource<Partner>(`/delivery-partners/${id}`, token, 4000)
  const assignment = useResource<WorkspaceOrder | null>('/delivery-partners/me/assignment', token, 2500)
  const [feedback, setFeedback] = useState<{ text: string; success: boolean }>()
  const [busy, setBusy] = useState(false)
  const [running, setRunning] = useState(false)
  const [position, setPosition] = useState<{ orderId: number; point: Point }>()
  const simulation = useRef<{ controller: AbortController; timer?: number } | null>(null)
  const order = assignment.data
  const pickup: Point | undefined = order?.pickup_latitude != null && order.pickup_longitude != null ? [order.pickup_latitude, order.pickup_longitude] : undefined
  const latest: Point | undefined = profile.data?.latitude != null && profile.data.longitude != null ? [profile.data.latitude, profile.data.longitude] : undefined

  function stop() {
    simulation.current?.controller.abort()
    window.clearTimeout(simulation.current?.timer)
    simulation.current = null
    setRunning(false)
  }
  useEffect(() => {
    window.addEventListener('offline', stop)
    return () => {
      window.removeEventListener('offline', stop)
      simulation.current?.controller.abort()
      window.clearTimeout(simulation.current?.timer)
    }
  }, [])
  useEffect(() => {
    if (order?.status !== 'OUT_FOR_DELIVERY' && simulation.current) stop()
  }, [order?.status])

  async function availability(status: 'AVAILABLE' | 'OFFLINE') {
    setBusy(true); setFeedback(undefined)
    try { await api(`/delivery-partners/${id}/availability`, { token, method: 'PATCH', body: { availability: status } }); profile.refresh() }
    catch (error) { setFeedback({ text: message(error), success: false }) }
    finally { setBusy(false) }
  }
  async function transition(status: OrderStatus) {
    if (!order) return
    setBusy(true); setFeedback(undefined)
    if (status === 'DELIVERED') stop()
    try {
      await changeStatus(token, order.id, order.status, status)
      if (status === 'DELIVERED') setFeedback({ text: 'Delivery completed. You are available again.', success: true })
    } catch (error) { setFeedback({ text: message(error), success: false }) }
    finally { assignment.refresh(); profile.refresh(); setBusy(false) }
  }
  function start() {
    const origin = pickup ?? latest
    if (!origin || order?.status !== 'OUT_FOR_DELIVERY' || simulation.current) return
    const run = { controller: new AbortController(), timer: undefined as number | undefined }
    simulation.current = run
    setRunning(true); setFeedback(undefined)
    let count = 0
    async function step() {
      if (run.controller.signal.aborted) return
      const point: Point = [origin![0] + count * 0.00032, origin![1] + count * 0.00024]
      try {
        await api(`/delivery-partners/${id}/location`, {
          token, method: 'PATCH', signal: run.controller.signal, body: { latitude: point[0], longitude: point[1] },
        })
        if (run.controller.signal.aborted) return
        setPosition({ orderId: order!.id, point }); profile.refresh()
        if (++count < 12) run.timer = window.setTimeout(step, 1600)
        else stop()
      } catch (error) {
        if (!run.controller.signal.aborted) { stop(); setFeedback({ text: message(error), success: false }) }
      }
    }
    void step()
  }
  return <>
    <Overview title="Rider workspace" text={profile.data ? `Hello, ${profile.data.name}. Manage availability and active deliveries.` : 'Manage availability and active deliveries.'} />
    {feedback && <Notice {...feedback} />}
    {(profile.error || assignment.error) && <Notice text={profile.error || assignment.error} />}
    <section className="panel availability"><div><h2>Your availability</h2><p>Set when you are ready to take orders.</p></div>
      {profile.data && <div className="actions"><Badge value={profile.data.availability} /><button className="button secondary" disabled={profile.data.availability === 'BUSY' || busy} onClick={() => void availability(profile.data!.availability === 'OFFLINE' ? 'AVAILABLE' : 'OFFLINE')}>{profile.data.availability === 'OFFLINE' ? 'Go available' : 'Go offline'}</button></div>}
    </section>
    <div className="section-head"><h2>Current delivery</h2></div>
    {assignment.loading && <p role="status">Checking for an assignment…</p>}
    {assignment.data === null && <Empty title="No delivery assigned" description="Stay available to receive the next nearby order." />}
    {order && <div className="rider-grid"><OrderCard order={order}>
      {order.status === 'READY' && <button className="button primary" disabled={busy} onClick={() => void transition('OUT_FOR_DELIVERY')}>Confirm pickup</button>}
      {order.status === 'OUT_FOR_DELIVERY' && <button className="button primary" disabled={busy} onClick={() => void transition('DELIVERED')}>Complete delivery</button>}
    </OrderCard>
      <section className="panel items"><h2><MapPin size={19} /> Pickup and rider location</h2>
        {pickup || latest ? <DeliveryMap key={order.id} point={position?.orderId === order.id ? position.point : latest} pickup={pickup} /> : <p>No coordinates available.</p>}
        <p className="map-detail">Demo GPS sends a short synthetic path around the pickup. It does not use a customer address.</p>
        <button className="button secondary" disabled={!running && (order.status !== 'OUT_FOR_DELIVERY' || !(pickup || latest))} onClick={running ? stop : start}>{running ? 'Stop GPS simulation' : 'Start GPS simulation'}</button>
      </section></div>}
  </>
}

export function Operations() {
  const { session } = useSession()
  const token = session!.access_token
  const orders = useResource<WorkspaceOrder[]>('/admin/orders', token, 4000)
  const partners = useResource<Partner[]>('/delivery-partners', token, 4000)
  const [name, setName] = useState('')
  const [busy, setBusy] = useState(false)
  const [feedback, setFeedback] = useState<{ text: string; success: boolean }>()
  const ready = orders.data?.filter(order => order.status === 'READY' && !order.partner_name) ?? []
  async function perform(action: () => Promise<unknown>, success: string) {
    setBusy(true); setFeedback(undefined)
    try { await action(); setFeedback({ text: success, success: true }); orders.refresh(); partners.refresh(); return true }
    catch (error) { setFeedback({ text: message(error), success: false }); return false }
    finally { setBusy(false) }
  }
  async function add(event: FormEvent) {
    event.preventDefault()
    if (await perform(() => api('/delivery-partners', { token, method: 'POST', body: { name } }), 'Partner registered. Provision their login with the local account command.')) setName('')
  }
  return <>
    <Overview title="Delivery operations" text="Monitor the rider fleet and assign orders that are ready for pickup.">
      <button className="button secondary" onClick={() => { orders.refresh(); partners.refresh() }}><RefreshCw size={16} /> Refresh</button>
    </Overview>
    <div className="stats">
      <Stat icon={<Bike size={20} />} label="Available riders" value={partners.data?.filter(partner => partner.availability === 'AVAILABLE').length ?? 0} />
      <Stat icon={<Activity size={20} />} label="Busy riders" value={partners.data?.filter(partner => partner.availability === 'BUSY').length ?? 0} />
      <Stat icon={<PackageCheck size={20} />} label="Ready, unassigned" value={ready.length} />
    </div>
    {feedback && <Notice {...feedback} />}
    {(orders.error || partners.error) && <Notice text={orders.error || partners.error} />}
    <div className="operations-grid">
      <section className="panel items"><h2>Delivery partners</h2>
        <form className="inline-form" onSubmit={event => void add(event)}><input aria-label="Partner name" placeholder="New partner’s name" value={name} onChange={event => setName(event.target.value)} required maxLength={150} /><button className="button secondary" disabled={busy}>Add partner</button></form>
        {partners.loading && <p role="status">Loading riders…</p>}
        {partners.data?.length === 0 && <p className="muted">No delivery partners yet.</p>}
        {partners.data?.map(partner => <div className="partner-row" key={partner.id}><div><h3>{partner.name}</h3><p>Rider #{partner.id}{partner.location_updated_at ? ` · Last location ${timeLabel(partner.location_updated_at)}` : ''}</p></div><Badge value={partner.availability} /></div>)}
      </section>
      <section className="panel items"><h2>Manual assignment</h2>
        {orders.loading && <p role="status">Loading orders…</p>}
        {ready.length === 0 && !orders.loading && <p className="muted">No READY orders are awaiting assignment.</p>}
        {ready.map(order => <div className="partner-row" key={order.id}><div><h3>Order #{order.id}</h3><p>{order.restaurant_name}</p></div>
          <button className="button primary" disabled={busy} onClick={() => void perform(() => api(`/orders/${order.id}/assignment`, { token, method: 'POST' }), `Order #${order.id} assigned.`)}>Assign rider</button>
        </div>)}
      </section>
    </div>
    <div className="section-head"><h2>Recent orders</h2></div>
    {orders.data?.length === 0 && <Empty title="No recent orders" description="New orders will appear once customers check out." />}
    <div className="workspace-grid">{orders.data?.map(order => <OrderCard key={order.id} order={order} />)}</div>
  </>
}
