import { expect, test, type Page } from '@playwright/test'
import { mkdirSync, readFileSync } from 'node:fs'

type Credentials = { email: string; password: string }
const external = Boolean(process.env.DISPATCH_E2E_BASE_URL)

async function signIn(page: Page, account: Credentials, route: RegExp) {
  await page.goto('/login')
  await page.getByLabel('Email', { exact: true }).fill(account.email)
  await page.getByLabel('Password', { exact: true }).fill(account.password)
  await page.getByRole('button', { name: 'Sign in' }).click()
  await expect(page).toHaveURL(route)
}

test('customer, restaurant, rider and admin complete the automatic delivery workflow', async ({ browser, baseURL }, testInfo) => {
  const accountsFile = process.env.DISPATCH_E2E_ACCOUNTS ?? '.demo/accounts.json'
  const accounts = JSON.parse(readFileSync(accountsFile, 'utf8')) as Record<string, Credentials>
  const screenshots = external ? testInfo.outputPath('screenshots') : 'docs/screenshots'
  mkdirSync(screenshots, { recursive: true })
  const desktop = { viewport: { width: 1440, height: 1000 }, baseURL }
  const customer = await browser.newPage(desktop)
  const kitchen = await browser.newPage(desktop)
  const rider = await browser.newPage({ viewport: { width: 430, height: 932 }, isMobile: true, deviceScaleFactor: 1, baseURL })
  const admin = await browser.newPage(desktop)
  const stranger = await browser.newPage(desktop)
  try {
    const versions: number[] = []
    let trackingUpstream: string | undefined
    const locationUpstreams = new Set<string>()
    if (external) {
      const session = await customer.context().newCDPSession(customer)
      await session.send('Network.enable')
      session.on('Network.webSocketHandshakeResponseReceived', ({ response }) => {
        trackingUpstream = Object.entries(response.headers)
          .find(([name]) => name.toLowerCase() === 'x-dispatch-upstream')?.[1]
      })
      rider.on('response', async response => {
        if (!response.ok() || !response.url().endsWith('/location') || response.request().method() !== 'PATCH') return
        const upstream = await response.headerValue('x-dispatch-upstream')
        if (upstream) locationUpstreams.add(upstream)
      })
    }
    customer.on('websocket', socket => {
      if (!socket.url().includes('/tracking')) return
      socket.on('framereceived', ({ payload }) => {
        const event = JSON.parse(payload.toString())
        if (event.type === 'update' && event.tracking.order_status === 'OUT_FOR_DELIVERY') {
          versions.push(event.tracking.location_version)
        }
      })
    })

    await Promise.all([
      signIn(customer, accounts.customer, /\/$/),
      signIn(kitchen, accounts.restaurant, /\/kitchen$/),
      signIn(rider, accounts.rider, /\/rider$/),
      signIn(admin, accounts.admin, /\/operations$/),
      signIn(stranger, accounts.stranger, /\/$/),
    ])
    await expect(rider.getByText('No delivery assigned')).toBeVisible()
    await admin.getByRole('textbox', { name: 'Partner name' }).fill('Demo reserve rider')
    await admin.getByRole('button', { name: 'Add partner' }).click()
    await expect(admin.getByText('Demo reserve rider', { exact: true })).toBeVisible()
    await expect(customer.getByRole('heading', { name: 'Find your next favourite' })).toBeVisible()
    await expect(customer.locator('.restaurant-card').first()).toBeVisible()
    await expect.poll(() => customer.locator('.restaurant-card img').first().evaluate((img: HTMLImageElement) => img.naturalWidth)).toBeGreaterThan(0)
    await customer.screenshot({ path: `${screenshots}/customer.png`, fullPage: true })
    await customer.getByRole('textbox', { name: 'Search restaurants or cuisines' }).fill('Tamarind')
    await customer.getByRole('link', { name: /Tamarind & Co/ }).click()
    const dish = customer.locator('.menu-item').filter({ hasText: 'Crispy masala dosa' })
    await dish.getByRole('button', { name: 'Add to cart' }).click()
    await expect(customer.getByText('Crispy masala dosa added to your cart.')).toBeVisible()
    await customer.getByRole('link', { name: 'View cart' }).click()
    await customer.getByRole('button', { name: 'Increase Crispy masala dosa' }).click()
    await expect(customer.getByText('₹370.00')).toBeVisible()
    await customer.getByLabel('Simulated payment').selectOption('FAILURE')
    await customer.getByRole('button', { name: 'Place order' }).click()
    await expect(customer.getByRole('alert')).toContainText('simulated payment was declined')
    await customer.getByLabel('Simulated payment').selectOption('SUCCESS')
    await customer.getByRole('button', { name: 'Place order' }).click()
    await expect(customer).toHaveURL(/\/orders\/\d+$/)
    await expect(customer.getByRole('heading', { name: 'Order progress' })).toBeVisible()
    const orderPath = new URL(customer.url()).pathname
    await stranger.goto(orderPath)
    await expect(stranger.getByRole('alert')).toContainText('Order not found')
    await stranger.goto('/operations')
    await expect(stranger).toHaveURL(/\/$/)
    const denied = await stranger.evaluate(async () => {
      const session = JSON.parse(sessionStorage.getItem('dispatch:session')!)
      return (await fetch('/api/admin/orders', { headers: { Authorization: `Bearer ${session.access_token}` } })).status
    })
    expect(denied).toBe(403)

    await expect(kitchen.getByText('2 × Crispy masala dosa')).toBeVisible()
    await kitchen.screenshot({ path: `${screenshots}/restaurant.png`, fullPage: true })
    await kitchen.getByRole('button', { name: 'Accept order' }).click()
    await kitchen.getByRole('button', { name: 'Start preparing' }).click()
    await kitchen.getByRole('button', { name: 'Mark ready' }).click()

    await expect(rider.getByRole('button', { name: 'Confirm pickup' })).toBeVisible({ timeout: 25_000 })
    await expect(kitchen.getByText('Asha Rao · Assigned rider')).toBeVisible()
    await expect(admin.getByText('Busy', { exact: true })).toBeVisible()
    await admin.screenshot({ path: `${screenshots}/admin.png`, fullPage: true })
    await rider.getByRole('button', { name: 'Confirm pickup' }).click()
    await expect(customer.getByText('Live updates', { exact: true })).toBeVisible({ timeout: 15_000 })
    await rider.getByRole('button', { name: 'Start GPS simulation' }).click()
    // Version 1 is the seeded location. The pickup status can reuse version 1.
    await expect.poll(() => new Set(versions.filter(version => version > 1)).size).toBeGreaterThanOrEqual(2)
    if (external) {
      await expect.poll(() => Boolean(trackingUpstream && [...locationUpstreams].some(ip => ip !== trackingUpstream)))
        .toBe(true)
      console.log(`WebSocket upstream ${trackingUpstream}, GPS upstreams ${[...locationUpstreams].join(', ')}`)
    }
    await rider.screenshot({ path: `${screenshots}/rider.png`, fullPage: true })
    await customer.screenshot({ path: `${screenshots}/tracking.png`, fullPage: true })
    await rider.getByRole('button', { name: 'Stop GPS simulation' }).click()
    await rider.getByRole('button', { name: 'Complete delivery' }).click()
    await expect(rider.getByText('Delivery completed. You are available again.')).toBeVisible()
    await expect(rider.getByText('Available', { exact: true })).toBeVisible()
    await expect(customer.locator('.badge-delivered')).toBeVisible()
    await expect(customer.getByRole('heading', { name: 'Live delivery tracking' })).toHaveCount(0)
    await customer.getByRole('button', { name: 'Sign out' }).click()
    await expect(customer).toHaveURL(/\/login$/)
  } finally {
    for (const page of [customer, kitchen, rider, admin, stranger]) await page.context().close()
  }
})
