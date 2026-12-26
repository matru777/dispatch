export type Role = 'CUSTOMER' | 'RESTAURANT' | 'DELIVERY_PARTNER' | 'ADMIN'
export type OrderStatus = 'PLACED' | 'ACCEPTED' | 'PREPARING' | 'READY' | 'OUT_FOR_DELIVERY' | 'DELIVERED' | 'CANCELLED'
export type Availability = 'OFFLINE' | 'AVAILABLE' | 'BUSY'
export type Outcome = 'SUCCESS' | 'FAILURE'
export type Point = [number, number]

export interface Account {
  id: string
  role: Role
  customer_id: number | null
  restaurant_id: number | null
  delivery_partner_id: number | null
}
export interface Login { access_token: string; expires_in: number; account: Account }
export interface Restaurant { id: number; name: string; cuisine: string; is_open: boolean; created_at: string }
export interface MenuItem { id: number; restaurant_id: number; name: string; price_paise: number; stock: number; is_available: boolean }
export interface OrderItem { menu_item_id: number; quantity: number; unit_price_paise: number }
export interface NamedItem extends OrderItem { name: string }
export interface OrderSummary { id: number; restaurant_id: number; customer_id: number; status: OrderStatus; total_price_paise: number; created_at: string }
export interface Order extends OrderSummary { items: OrderItem[] }
export interface HistoryEvent { status: OrderStatus; changed_at: string }
export interface Cart { customer_id: number; restaurant_id: number | null; total_price_paise: number; items: NamedItem[] }
export interface Payment { id: number; order_id: number | null; customer_id: number; amount_paise: number; status: 'SUCCEEDED' | 'DECLINED'; created_at: string }
export interface Checkout { order: Order | null; payment: Payment }
export interface WorkspaceOrder {
  id: number
  restaurant_name: string
  status: OrderStatus
  total_price_paise: number
  created_at: string
  pickup_latitude: number | null
  pickup_longitude: number | null
  partner_name: string | null
  assigned_at: string | null
  completed_at: string | null
  items: NamedItem[]
}
export interface Partner { id: number; name: string; availability: Availability; latitude: number | null; longitude: number | null; location_updated_at: string | null }
export interface Tracking { order_id: number; order_status: OrderStatus; partner_id: number; latitude: number | null; longitude: number | null; location_updated_at: string | null; location_version: number }
export type TrackingEvent = { type: 'snapshot' | 'update'; tracking: Tracking } | { type: 'ended'; order_status: OrderStatus | null }
