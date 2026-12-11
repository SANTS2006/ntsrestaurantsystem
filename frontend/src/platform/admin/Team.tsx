import { useState, type FormEvent } from 'react'
import { ApiError, api } from '../../lib/api'
import { ErrorState, Field, Modal, PageHeader, Skeleton, Spinner, useAsync, useDocumentTitle, useToast } from '../../ui/kit'

type Admin = { id: number; email: string; full_name: string; role: string; role_label: string; is_active: boolean; mfa_enabled: boolean; last_login: string | null }
type Data = { roles: { id: string; label: string; permissions: string[] }[]; admins: Admin[] }
const msg = (e: unknown) => (e instanceof ApiError ? (Object.values(e.fieldErrors())[0] ?? e.message) : 'Something went wrong.')

/** The platform team: who may do what. Super administrators only. */
export default function Team() {
  useDocumentTitle('Platform team')
  const toast = useToast()
  const d = useAsync(() => api<Data>('/platform/admins/'), [])
  const [adding, setAdding] = useState(false)
  const [v, setV] = useState({ email: '', full_name: '', platform_role: 'support_admin' })
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  async function patch(a: Admin, body: Record<string, unknown>) {
    try { await api(`/platform/admins/${a.id}/`, { method: 'PATCH', body }); d.reload() } catch (e) { toast(msg(e)) }
  }
  async function add(e: FormEvent) {
    e.preventDefault()
    setBusy(true); setError('')
    try { await api('/platform/admins/', { body: v }); toast('Administrator added. They set their password from the email we sent.'); setAdding(false); d.reload() } catch (err) { setError(msg(err)) } finally { setBusy(false) }
  }
  if (d.error) return <ErrorState message={d.error} onRetry={d.reload} />
  if (!d.data) return <Skeleton h={160} />
  return (
    <>
      <PageHeader title="Platform team" subtitle="Each administrator has a role that decides what they can see and do."><button className="btn" onClick={() => setAdding(true)}>Add administrator</button></PageHeader>
      <div className="card table-wrap"><table className="tbl"><thead><tr><th>Administrator</th><th>Role</th><th>Two-step</th><th>Status</th><th /></tr></thead><tbody>
        {d.data.admins.map((a) => (
          <tr key={a.id}><td><b>{a.full_name || a.email}</b><div className="muted">{a.email}</div></td>
            <td><select className="input" value={a.role} onChange={(e) => void patch(a, { platform_role: e.target.value })}>{d.data!.roles.map((r) => <option key={r.id} value={r.id}>{r.label}</option>)}</select></td>
            <td>{a.mfa_enabled ? 'On' : 'Off'}</td><td><span className={`badge ${a.is_active ? 'active' : 'suspended'}`}>{a.is_active ? 'active' : 'deactivated'}</span></td>
            <td><button className="btn sm secondary" onClick={() => void patch(a, { is_active: !a.is_active })}>{a.is_active ? 'Deactivate' : 'Activate'}</button></td></tr>
        ))}
      </tbody></table></div>
      {adding && (
        <Modal title="Add administrator" onClose={() => setAdding(false)}>
          <form onSubmit={add} noValidate>
            {error && <div className="alert error" role="alert">{error}</div>}
            <Field label="Email">{(p) => <input {...p} className="input" type="email" placeholder="Enter their email" value={v.email} onChange={(e) => setV({ ...v, email: e.target.value })} />}</Field>
            <Field label="Full name">{(p) => <input {...p} className="input" placeholder="Enter their name" value={v.full_name} onChange={(e) => setV({ ...v, full_name: e.target.value })} />}</Field>
            <Field label="Role">{(p) => <select {...p} className="input" value={v.platform_role} onChange={(e) => setV({ ...v, platform_role: e.target.value })}>{d.data!.roles.map((r) => <option key={r.id} value={r.id}>{r.label}</option>)}</select>}</Field>
            <button className="btn" disabled={busy || !v.email}>{busy ? <Spinner /> : 'Add and send invitation'}</button>
          </form>
        </Modal>
      )}
    </>
  )
}
