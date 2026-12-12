import { fireEvent, render, screen } from '@testing-library/react'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import SiteLayout from '../platform/site/SiteLayout'

const SECRET = 'a8Kp92LmQx7Nw4BcT5Yz1Rj6Hd3Fs9Vb'
let assign: ReturnType<typeof vi.fn>
let fetchMock: ReturnType<typeof vi.fn>

function setup() {
  assign = vi.fn()
  vi.stubGlobal('location', { ...window.location, assign, replace: vi.fn(), origin: 'http://localhost', hostname: 'localhost', pathname: '/', protocol: 'http:' })
  fetchMock = vi.fn(async (url: RequestInfo | URL) => String(url).includes('/auth/platform-access/')
    ? new Response(JSON.stringify({ success: true, data: { secret: SECRET } }), { status: 200 })
    : new Response(JSON.stringify({ success: true, data: { platform_name: 'P', whatsapp_number: '', support_email: '' } }), { status: 200 }))
  vi.stubGlobal('fetch', fetchMock)
  render(
    <MemoryRouter initialEntries={['/']}>
      <Routes>
        <Route element={<SiteLayout />}><Route index element={<div>home page</div>} /></Route>
        <Route path="/login" element={<div>login page</div>} />
      </Routes>
    </MemoryRouter>,
  )
  return screen.getByTestId('secret-area')
}

const asked = () => fetchMock.mock.calls.filter((c) => String(c[0]).includes('/auth/platform-access/')).length

describe('hidden platform login access', () => {
  beforeEach(() => { vi.useFakeTimers({ toFake: ['Date'] }) })
  afterEach(() => { vi.useRealTimers(); vi.unstubAllGlobals() })

  it('has no visible login button or link in the navigation', () => {
    setup()
    expect(screen.queryByRole('link', { name: /log ?in|sign ?in/i })).toBeNull()
    expect(screen.queryByRole('button', { name: /log ?in|sign ?in/i })).toBeNull()
  })

  it('does not navigate after four clicks', () => {
    const area = setup()
    for (let i = 0; i < 4; i++) fireEvent.click(area)
    expect(asked()).toBe(0)
  })

  it('asks the server for a new secret address after five quick clicks and opens its login page', async () => {
    const area = setup()
    for (let i = 0; i < 5; i++) fireEvent.click(area)
    await vi.waitFor(() => expect(assign).toHaveBeenCalledWith(`/${SECRET}/login`))
    expect(asked()).toBe(1)
    for (let i = 0; i < 4; i++) fireEvent.click(area) // the counter was reset: four more clicks do nothing
    expect(asked()).toBe(1)
  })

  it('needs the clicks to be consecutive: a click on a link or on the logo text in between starts the count again', () => {
    const area = setup()
    for (let i = 0; i < 3; i++) fireEvent.click(area)
    fireEvent.click(document.querySelector('header.nav .logo')!)
    for (let i = 0; i < 2; i++) fireEvent.click(area)
    expect(asked()).toBe(0)
  })

  it('counts clicks on any empty part of the navbar, but not on its links or buttons', async () => {
    setup()
    const bar = document.querySelector('header.nav')!
    for (let i = 0; i < 5; i++) fireEvent.click(bar.querySelector('.menu-btn')!) // buttons and links never count
    expect(asked()).toBe(0)
    for (let i = 0; i < 5; i++) fireEvent.click(bar)
    await vi.waitFor(() => expect(asked()).toBe(1))
  })

  it('restarts the count when clicks are too slow', () => {
    const area = setup()
    for (let i = 0; i < 4; i++) fireEvent.click(area)
    vi.setSystemTime(Date.now() + 5000)
    fireEvent.click(area)
    expect(asked()).toBe(0)
  })
})
