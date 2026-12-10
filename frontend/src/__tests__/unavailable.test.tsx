import { render, screen } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { SiteProvider } from '../tenant/SiteContext'
import Unavailable from '../ui/Unavailable'

describe('unavailable restaurant pages', () => {
  afterEach(() => { vi.unstubAllGlobals() })

  it('look different for a suspended and a removed restaurant and show nothing private', () => {
    const { container, rerender } = render(<Unavailable kind="suspended" />)
    expect(screen.getByRole('heading').textContent).toBe('This Restaurant Is Temporarily Unavailable')
    expect(container.querySelector('.paused')).toBeTruthy()
    rerender(<Unavailable kind="deleted" />)
    expect(screen.getByRole('heading').textContent).toBe('This Restaurant Website Is No Longer Available')
    expect(container.querySelector('.gone')).toBeTruthy()
    expect(screen.getByRole('link', { name: /main website/i }).getAttribute('href')).toBe('/')
  })

  it('is what the site shows when the server answers that the restaurant is suspended or deleted', async () => {
    for (const [code, status, title] of [['restaurant_suspended', 403, /Temporarily Unavailable/], ['restaurant_deleted', 410, /No Longer Available/]] as const) {
      vi.stubGlobal('fetch', vi.fn(async () => new Response(JSON.stringify({ success: false, error: { code, message: 'x' } }), { status })))
      const { unmount } = render(<SiteProvider><p>restaurant page</p></SiteProvider>)
      expect((await screen.findByRole('heading')).textContent).toMatch(title)
      expect(screen.queryByText('restaurant page')).toBeNull()
      unmount()
    }
  })
})
