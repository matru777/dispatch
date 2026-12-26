import { useEffect, useRef, useState } from 'react'
import L from 'leaflet'
import 'leaflet/dist/leaflet.css'
import { MapPin, Radio } from 'lucide-react'
import { api, ApiError, message } from './api'
import type { Point, Tracking, TrackingEvent } from './types'
import { timeLabel } from './ui'

const riderIcon = L.divIcon({ html: '<span class="courier-dot"></span>', className: 'map-marker', iconSize: [22, 22], iconAnchor: [11, 11] })
const pickupIcon = L.divIcon({ html: '<span class="pickup-dot"></span>', className: 'map-marker', iconSize: [22, 22], iconAnchor: [11, 11] })

export function DeliveryMap({ point, pickup }: { point?: Point; pickup?: Point }) {
  const container = useRef<HTMLDivElement>(null)
  const map = useRef<L.Map | null>(null)
  const rider = useRef<L.Marker | null>(null)
  const shop = useRef<L.Marker | null>(null)
  const [tileError, setTileError] = useState(false)
  const lat = point?.[0], lon = point?.[1], pickupLat = pickup?.[0], pickupLon = pickup?.[1]

  useEffect(() => {
    const instance = L.map(container.current!, { scrollWheelZoom: false, preferCanvas: true }).setView([12.9716, 77.5946], 13)
    const tiles = L.tileLayer('https://tile.openstreetmap.org/{z}/{x}/{y}.png', {
      maxZoom: 19, attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap contributors</a>',
    }).addTo(instance)
    tiles.on('tileerror', () => setTileError(true))
    tiles.on('tileload', () => setTileError(false))
    map.current = instance
    return () => { instance.remove(); map.current = null; rider.current = null; shop.current = null }
  }, [])

  useEffect(() => {
    if (pickupLat === undefined || pickupLon === undefined || !map.current) return
    const point: Point = [pickupLat, pickupLon]
    if (!shop.current) {
      shop.current = L.marker(point, { icon: pickupIcon, title: 'Restaurant pickup' }).addTo(map.current)
      if (!rider.current) map.current.setView(point, 15)
    } else shop.current.setLatLng(point)
  }, [pickupLat, pickupLon])

  useEffect(() => {
    const instance = map.current
    if (lat === undefined || lon === undefined || !instance) return
    if (!rider.current) {
      rider.current = L.marker([lat, lon], { icon: riderIcon, title: 'Courier location' }).addTo(instance)
      if (shop.current) instance.fitBounds(L.latLngBounds([shop.current.getLatLng(), rider.current.getLatLng()]), { padding: [36, 36], maxZoom: 16 })
      else instance.setView([lat, lon], 15)
      return
    }
    const marker = rider.current
    const origin = marker.getLatLng()
    if (origin.lat === lat && origin.lng === lon) return
    const started = performance.now()
    const duration = window.matchMedia('(prefers-reduced-motion: reduce)').matches ? 0 : 450
    let frame: number
    function animate(now: number) {
      const fraction = duration ? Math.min(1, (now - started) / duration) : 1
      marker.setLatLng([origin.lat + (lat! - origin.lat) * fraction, origin.lng + (lon! - origin.lng) * fraction])
      if (fraction < 1) frame = requestAnimationFrame(animate)
    }
    if (!instance.getBounds().pad(-0.1).contains([lat, lon])) instance.panTo([lat, lon])
    frame = requestAnimationFrame(animate)
    return () => cancelAnimationFrame(frame)
  }, [lat, lon])

  return <div className="map-wrap"><div className="map" aria-label="Delivery location map" ref={container} />
    {tileError && <p className="map-warning">Map tiles unavailable. Location markers still use the received coordinates.</p>}
  </div>
}

export function newerTracking(previous: Tracking | undefined, incoming: Tracking): Tracking {
  return previous && previous.location_version > incoming.location_version ? previous : incoming
}

export function LiveTracking({ orderId, token, onEnd }: { orderId: number; token: string; onEnd: () => void }) {
  const [snapshot, setSnapshot] = useState<Tracking>()
  const [status, setStatus] = useState('Connecting…')
  const [now, setNow] = useState(Date.now())

  useEffect(() => {
    const clock = window.setInterval(() => setNow(Date.now()), 5000)
    return () => window.clearInterval(clock)
  }, [])

  useEffect(() => {
    const controller = new AbortController()
    let socket: WebSocket | undefined
    let retry: number | undefined
    let delay = 1500
    let ended = false
    const path = `/orders/${orderId}/tracking`
    const put = (point: Tracking) => setSnapshot(previous => newerTracking(previous, point))
    function schedule() {
      if (ended || controller.signal.aborted) return
      retry = window.setTimeout(connect, delay)
      delay = Math.min(delay * 2, 10000)
    }
    async function connect() {
      try {
        const latest = await api<Tracking>(path, { token, signal: controller.signal })
        if (controller.signal.aborted) return
        put(latest)
        await api(`${path}/session`, { token, method: 'POST', signal: controller.signal })
        if (controller.signal.aborted) return
        const scheme = location.protocol === 'https:' ? 'wss:' : 'ws:'
        socket = new WebSocket(`${scheme}//${location.host}/api${path}`)
        socket.onmessage = event => {
          const update = JSON.parse(event.data as string) as TrackingEvent
          if (update.type === 'ended') {
            ended = true; setStatus('Delivery completed'); setSnapshot(undefined); socket?.close(); onEnd()
          } else {
            delay = 1500
            put(update.tracking); setStatus('Live updates')
          }
        }
        socket.onclose = event => {
          if (controller.signal.aborted || ended) return
          if (event.code === 4409 || event.code === 4404) onEnd()
          setStatus('Reconnecting…'); schedule()
        }
      } catch (error) {
        if (controller.signal.aborted) return
        if (error instanceof ApiError && error.status === 409) {
          setStatus('Waiting for an active assignment'); schedule()
        } else {
          setStatus(message(error))
          if (!(error instanceof ApiError) || error.status >= 500 || error.status === 429) schedule()
        }
      }
    }
    void connect()
    return () => { controller.abort(); window.clearTimeout(retry); if (socket) { socket.onclose = null; socket.close() } }
  }, [orderId, token, onEnd])

  const point: Point | undefined = snapshot?.latitude != null && snapshot.longitude != null ? [snapshot.latitude, snapshot.longitude] : undefined
  const stale = snapshot?.location_updated_at && now - new Date(snapshot.location_updated_at).getTime() > 30000
  return <section className="panel items tracking">
    <div className="section-head"><h2><Radio size={20} /> Live delivery tracking</h2><span className="muted" role="status">{status}</span></div>
    {point ? <DeliveryMap point={point} /> : <div className="map-empty"><MapPin size={22} /> Waiting for the rider’s location</div>}
    {snapshot?.location_updated_at && <p className="map-detail">{stale ? 'Location may be stale · ' : ''}Last received at {timeLabel(snapshot.location_updated_at)}. Coordinates reflect the latest point Dispatch received.</p>}
  </section>
}
