import { useRef, useState } from 'react'
import { Link, useNavigate, useParams } from 'react-router-dom'
import { ArrowDown, ArrowRight, Check, Clock3, MapPin, Search, ShoppingBag, Utensils } from 'lucide-react'
import { api, ApiError, changeStatus, clearPurchase, message, pendingPurchase } from './api'
import { useSession } from './session'
import { Back, Badge, Empty, lifecycle, money, Notice, timeLabel, titleCase, useResource } from './ui'
import { LiveTracking } from './tracking'
import type { Cart, Checkout, HistoryEvent, MenuItem, Order, OrderSummary, Outcome, Restaurant } from './types'

function foodImage(cuisine: string, id: number) {
  const name = /tamil|south|kerala|andhra/i.test(cuisine) ? 'dosa'
    : /hyderabad|mughlai|biryani/i.test(cuisine) ? 'biryani'
    : /punjab|north|delhi/i.test(cuisine) ? 'dal' : ['curry', 'dal', 'biryani'][id % 3]
  return `/food/${name}.jpg`
}

export function Explore() {
  const restaurants = useResource<Restaurant[]>('/restaurants')
  const [search, setSearch] = useState('')
  const [filter, setFilter] = useState('All restaurants')
  const cuisines = Array.from(new Set(restaurants.data?.map(item => item.cuisine))).slice(0, 6)
  const matches = restaurants.data?.filter(item =>
    (filter === 'All restaurants' || filter === item.cuisine)
    && (item.name + ' ' + item.cuisine).toLowerCase().includes(search.trim().toLowerCase()))
  return <>
    <section className="hero">
      <div className="hero-copy">
        <p className="overline"><MapPin size={15} /> Local kitchens</p>
        <h1>Good food,<br />on the <em>way.</em></h1>
        <p>Explore local kitchens, order your favourites, and follow your delivery from the first sizzle to your doorstep.</p>
        <a className="button primary" href="#restaurants">Explore restaurants <ArrowDown size={16} /></a>
      </div>
      <img src="/food/hero.jpg" alt="An Indian thali with curries and flatbread" />
    </section>
    <section id="restaurants" className="catalog">
      <div className="section-head">
        <div><h2>Find your next favourite</h2><p>Browse kitchens and see what’s on the menu.</p></div>
        <label className="search"><Search size={18} /><input aria-label="Search restaurants or cuisines" value={search} onChange={e => setSearch(e.target.value)} placeholder="Search restaurants or cuisines" /></label>
      </div>
      <div className="chips" aria-label="Cuisine filters">
        {['All restaurants', ...cuisines].map(cuisine => <button key={cuisine} className={filter === cuisine ? 'selected' : ''} aria-pressed={filter === cuisine} onClick={() => setFilter(cuisine)}>{cuisine}</button>)}
      </div>
      {restaurants.loading && <p role="status">Loading restaurants…</p>}
      {restaurants.error && <Notice text={restaurants.error} />}
      {matches?.length === 0 && <Empty title="No restaurants found" description="Try another search or clear your filters." />}
      <div className="restaurant-grid">
        {matches?.map(item => <Link key={item.id} to={`/restaurants/${item.id}`} className="restaurant-card">
          <div className="food-cover"><img src={foodImage(item.cuisine, item.id)} alt="" /><span className="food-status">{item.is_open ? 'Open' : 'Closed'}</span></div>
          <div className="restaurant-copy"><div><h3>{item.name}</h3><p><Utensils size={14} /> {item.cuisine}</p></div><ArrowRight size={19} /></div>
        </Link>)}
      </div>
    </section>
  </>
}

export function Menu() {
  const { id } = useParams()
  const { session } = useSession()
  const navigate = useNavigate()
  const place = useResource<Restaurant>(`/restaurants/${id}`)
  const menu = useResource<MenuItem[]>(`/restaurants/${id}/menu`)
  const [feedback, setFeedback] = useState<{ text: string; success: boolean }>()
  const [busy, setBusy] = useState<number | null>(null)
  async function add(item: MenuItem) {
    if (!session) { navigate('/login', { state: { from: location.pathname } }); return }
    setBusy(item.id); setFeedback(undefined)
    try {
      await api(`/customers/${session.account.customer_id}/cart/items`, {
        token: session.access_token, method: 'POST', body: { menu_item_id: item.id, quantity: 1 },
      })
      setFeedback({ text: `${item.name} added to your cart.`, success: true })
    } catch (error) { setFeedback({ text: message(error), success: false }) }
    finally { setBusy(null) }
  }
  return <>
    <Back to="/">Restaurants</Back>
    {(place.loading || menu.loading) && <p role="status">Loading menu…</p>}
    {(place.error || menu.error) && <Notice text={place.error || menu.error} />}
    {place.data && <>
      <header className="menu-hero" style={{ backgroundImage: `linear-gradient(90deg,#131c18ed,#131c1833), url(${foodImage(place.data.cuisine, place.data.id)})` }}>
        <p className="overline">{place.data.cuisine} kitchen</p><h1>{place.data.name}</h1>
        <p>{place.data.is_open ? 'Open for orders' : 'Currently closed'}</p>
      </header>
      <div className="section-head"><h2>Menu</h2><Link className="button secondary" to="/cart"><ShoppingBag size={16} /> View cart</Link></div>
      {feedback && <Notice {...feedback} />}
      {menu.data?.length === 0 && <Empty title="The menu is empty" description="Check back when the kitchen adds dishes." />}
      <div className="menu-grid">
        {menu.data?.map(item => <article key={item.id} className="panel menu-item">
          <div><h3>{item.name}</h3><p>{money(item.price_paise)}</p></div>
          <button className="button secondary" disabled={!item.is_available || !item.stock || !place.data?.is_open || busy !== null} onClick={() => void add(item)}>
            {!item.is_available || !item.stock ? 'Unavailable' : busy === item.id ? 'Adding…' : 'Add to cart'}
          </button>
        </article>)}
      </div>
    </>}
  </>
}

export function CartPage() {
  const { session } = useSession()
  const navigate = useNavigate()
  const account = session!.account
  const token = session!.access_token
  const path = `/customers/${account.customer_id}/cart`
  const cart = useResource<Cart>(path, token)
  const [pending, setPending] = useState(() => pendingPurchase(account.id))
  const [outcome, setOutcome] = useState<Outcome>('SUCCESS')
  const [feedback, setFeedback] = useState('')
  const [busy, setBusy] = useState(false)
  const inFlight = useRef(false)
  async function checkout() {
    if (inFlight.current) return
    const intent = pendingPurchase(account.id, outcome)!
    inFlight.current = true; setPending(intent); setBusy(true); setFeedback('')
    try {
      const result = await api<Checkout>(`${path}/checkout`, {
        token, method: 'POST', key: intent.key, body: { payment_outcome: intent.outcome }, accept: [402],
      })
      clearPurchase(account.id); setPending(null)
      if (result.order) navigate(`/orders/${result.order.id}`)
      else setFeedback('The simulated payment was declined. Your items are still in your cart.')
      cart.refresh()
    } catch (error) {
      if (error instanceof ApiError && error.status < 500 && ![401, 408, 429].includes(error.status)) {
        clearPurchase(account.id); setPending(null); cart.refresh()
      }
      setFeedback(message(error))
    } finally { inFlight.current = false; setBusy(false) }
  }
  async function update(id: number, quantity: number) {
    setBusy(true); setFeedback('')
    try {
      await api(`${path}/items/${id}`, { token, method: quantity ? 'PATCH' : 'DELETE', body: quantity ? { quantity } : undefined })
      cart.refresh()
    } catch (error) { setFeedback(message(error)) }
    finally { setBusy(false) }
  }
  return <>
    <Back to="/">Keep browsing</Back><h1 className="page-title">Your cart</h1>
    {(cart.error || feedback) && <Notice text={feedback || cart.error} />}
    {pending && <Notice text="A checkout result is pending. Retry the same checkout before changing the cart." />}
    {cart.loading && <p role="status">Loading cart…</p>}
    {cart.data?.items.length === 0 && !pending && <Empty title="Your cart is empty" description="Add something from a local kitchen."><Link className="button primary" to="/">Browse restaurants</Link></Empty>}
    {!!(cart.data?.items.length || pending) && <div className="detail-grid">
      <section className="panel items"><h2>Items</h2>
        {cart.data?.items.map(item => <div className="cart-row" key={item.menu_item_id}>
          <div><h3>{item.name}</h3><p>{money(item.unit_price_paise)} each</p></div>
          <div className="stepper"><button aria-label={`Decrease ${item.name}`} disabled={busy || !!pending} onClick={() => void update(item.menu_item_id, item.quantity - 1)}>−</button><span>{item.quantity}</span><button aria-label={`Increase ${item.name}`} disabled={busy || !!pending} onClick={() => void update(item.menu_item_id, item.quantity + 1)}>+</button></div>
          <button className="text-button" disabled={busy || !!pending} onClick={() => void update(item.menu_item_id, 0)}>Remove</button>
        </div>)}
      </section>
      <aside className="panel items"><h2>Checkout</h2><div className="summary-line"><span>Total</span><strong>{money(cart.data?.total_price_paise ?? 0)}</strong></div>
        <label className="field">Simulated payment<select disabled={!!pending || busy} value={pending?.outcome ?? outcome} onChange={event => setOutcome(event.target.value as Outcome)}><option value="SUCCESS">Approve payment</option><option value="FAILURE">Decline payment</option></select></label>
        <button className="button primary wide" disabled={busy} onClick={() => void checkout()}>{busy ? 'Working…' : pending ? 'Retry checkout' : 'Place order'} <ArrowRight size={17} /></button>
      </aside>
    </div>}
  </>
}

export function OrderList() {
  const { session } = useSession()
  const customer = session!.account.customer_id
  const token = session!.access_token
  const orders = useResource<OrderSummary[]>(`/customers/${customer}/orders`, token, 5000)
  const places = useResource<Restaurant[]>('/restaurants')
  return <><h1 className="page-title">Your orders</h1><p className="muted">Follow active orders and revisit past deliveries.</p>
    {orders.error && <Notice text={orders.error} />}
    {orders.loading && <p role="status">Loading orders…</p>}
    {orders.data?.length === 0 && <Empty title="No orders yet" description="Your first order will appear here."><Link className="button primary" to="/">Find a restaurant</Link></Empty>}
    <div className="stack">{orders.data?.map(order => <Link className="panel order-link" key={order.id} to={`/orders/${order.id}`}>
      <div><h3>{places.data?.find(item => item.id === order.restaurant_id)?.name ?? `Order #${order.id}`}</h3><p>Order #{order.id} · {new Date(order.created_at).toLocaleDateString()}</p></div>
      <Badge value={order.status} /><strong>{money(order.total_price_paise)}</strong><ArrowRight size={18} />
    </Link>)}</div>
  </>
}

export function OrderDetail() {
  const { id } = useParams()
  const { session } = useSession()
  const token = session!.access_token
  const order = useResource<Order>(`/orders/${id}`, token, 3500)
  const history = useResource<HistoryEvent[]>(`/orders/${id}/history`, token, 3500)
  const menu = useResource<MenuItem[]>(order.data ? `/restaurants/${order.data.restaurant_id}/menu` : null)
  const place = useResource<Restaurant>(order.data ? `/restaurants/${order.data.restaurant_id}` : null)
  const [feedback, setFeedback] = useState('')
  const [busy, setBusy] = useState(false)
  async function cancel() {
    if (!order.data) return
    setBusy(true)
    try { await changeStatus(token, order.data.id, order.data.status, 'CANCELLED'); setFeedback(''); order.refresh(); history.refresh() }
    catch (error) { setFeedback(message(error)) }
    finally { setBusy(false) }
  }
  return <><Back to="/orders">Your orders</Back>
    {order.loading && <p role="status">Loading order…</p>}
    {(order.error || history.error || feedback) && <Notice text={order.error || history.error || feedback} />}
    {order.data && <><div className="section-head"><div><h1 className="page-title">Order #{order.data.id}</h1><p>{place.data?.name}</p></div><Badge value={order.data.status} /></div>
      <div className="detail-grid"><section className="panel items"><h2>Order progress</h2>
        <ol className="timeline">
          {(order.data.status === 'CANCELLED'
            ? [...new Set([...(history.data ?? []).map(item => item.status), 'CANCELLED' as const])]
            : lifecycle).map(status => {
              const event = history.data?.find(item => item.status === status)
              return <li key={status} className={event ? 'done' : ''}><span>{event ? <Check size={14} /> : <Clock3 size={14} />}</span><strong>{titleCase(status)}</strong>{event && <time>{timeLabel(event.changed_at)}</time>}</li>
            })}
        </ol>
        {['PLACED', 'ACCEPTED'].includes(order.data.status) && <button className="button secondary" disabled={busy} onClick={() => void cancel()}>Cancel order</button>}
      </section><aside className="panel items"><h2>Order summary</h2>
        {order.data.items.map(item => <div key={item.menu_item_id} className="summary-line"><span>{item.quantity} × {menu.data?.find(dish => dish.id === item.menu_item_id)?.name ?? `Item #${item.menu_item_id}`}</span><strong>{money(item.quantity * item.unit_price_paise)}</strong></div>)}
        <div className="summary-line total"><span>Total</span><strong>{money(order.data.total_price_paise)}</strong></div>
      </aside></div>
      {['READY', 'OUT_FOR_DELIVERY'].includes(order.data.status) && <LiveTracking key={id} orderId={order.data.id} token={token} onEnd={order.refresh} />}
    </>}
  </>
}
