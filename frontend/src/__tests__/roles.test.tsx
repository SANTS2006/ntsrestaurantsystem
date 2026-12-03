import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { can } from '../lib/permissions'
import { RoleSwitcher } from '../ui/RoleSwitcher'

const roles = [{ role: 'manager', label: 'Branch Manager' }, { role: 'cashier', label: 'Cashier' }]

describe('role switching', () => {
  afterEach(() => { vi.unstubAllGlobals() })

  it('is only offered to people with more than one role', () => {
    const { container } = render(<RoleSwitcher roles={roles.slice(0, 1)} active="manager" />)
    expect(container.innerHTML).toBe('')
  })

  it('asks the server to switch, then reloads the workspace', async () => {
    const fetch = vi.fn(async (_url: unknown, _init?: RequestInit) => new Response(JSON.stringify({ success: true, data: { role: 'cashier' } }), { status: 200 }))
    vi.stubGlobal('fetch', fetch)
    const done = vi.fn()
    render(<RoleSwitcher roles={roles} active="manager" onSwitched={done} />)
    fireEvent.change(screen.getByRole('combobox'), { target: { value: 'cashier' } })
    await waitFor(() => expect(done).toHaveBeenCalled())
    expect(String(fetch.mock.calls[0][0])).toContain('/auth/switch-role/')
    expect(fetch.mock.calls[0][1]?.body).toBe(JSON.stringify({ role: 'cashier' }))
  })

  it('gives the screens only what the active role may do', () => {
    expect(can('manager', 'manage.use')).toBe(true)
    expect(can('cashier', 'manage.use')).toBe(false)
  })
})
