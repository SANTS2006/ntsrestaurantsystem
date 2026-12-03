import { Repeat } from 'lucide-react'
import { useState } from 'react'
import { ApiError, api } from '../lib/api'
import { TENANT_BASE } from '../lib/config'
import { useToast } from './kit'

export type HeldRole = { role: string; label: string }

/** A full page load, so that nothing loaded under the previous role (screens, live connection, cached lists) stays around. */
export const openWorkspace = () => window.location.assign(`${TENANT_BASE}/manage`)

/** "Working as": shown to people with more than one role. The server applies only the permissions of the role chosen here. */
export function RoleSwitcher({ roles, active, onSwitched = openWorkspace }: { roles: HeldRole[]; active: string; onSwitched?: () => void }) {
  const toast = useToast()
  const [busy, setBusy] = useState(false)
  if (roles.length < 2) return null

  async function change(role: string) {
    setBusy(true)
    try {
      await api('/auth/switch-role/', { body: { role } })
      onSwitched()
    } catch (e) {
      toast(e instanceof ApiError ? e.message : 'Could not switch role.')
      setBusy(false)
    }
  }
  return (
    <label className="role-switch">
      <Repeat size={15} aria-hidden />
      <span>Working as</span>
      <select className="input" value={active} disabled={busy} onChange={(e) => void change(e.target.value)}>
        {roles.map((r) => <option key={r.role} value={r.role}>{r.label}</option>)}
      </select>
    </label>
  )
}
