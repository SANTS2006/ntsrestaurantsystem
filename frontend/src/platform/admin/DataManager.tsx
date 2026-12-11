import { useState } from 'react'
import { ApiError, api } from '../../lib/api'
import { useAuth } from '../../lib/auth'
import { Empty, ErrorState, Field, Modal, PageHeader, Skeleton, Spinner, useAsync, useDocumentTitle, useToast } from '../../ui/kit'
import { usePrompt } from '../../ui/dialogs'
import PhoneInput from '../../ui/PhoneInput'

type Row = { id: number; restaurant: string; label: string; detail: string; removed: boolean; full_name?: string; name?: string; phone?: string; address?: string; email?: string }
type Data = { editable: string[]; results: Row[] }
const KINDS = [['people', 'People'], ['branches', 'Branches'], ['products', 'Products']] as const
const LABELS: Record<string, string> = { full_name: 'Full name', name: 'Name', phone: 'Phone', address: 'Address', email: 'Email', description: 'Description' }
const msg = (e: unknown) => (e instanceof ApiError ? (Object.values(e.fieldErrors())[0] ?? e.message) : 'Something went wrong.')

/** Find, correct, remove and restore records of any restaurant. Every change needs a reason and is audited; nothing is physically deleted. */
export default function DataManager() {
  useDocumentTitle('Data management')
  const toast = useToast()
  const prompt = usePrompt()
  const { me } = useAuth()
  const canEdit = !!me?.platform_permissions?.some((p) => p === '*' || p === 'data.manage')
  const [kind, setKind] = useState<string>('people')
  const [q, setQ] = useState('')
  const [state, setState] = useState('')
  const list = useAsync(() => api<Data>(`/platform/data/${kind}/`, { params: { q: q || undefined, state: state || undefined } }), [kind, q, state])
  const [editing, setEditing] = useState<Row | null>(null)
  async function toggle(r: Row) {
    const reason = await prompt({ title: `${r.removed ? 'Restore' : 'Remove'} ${r.label}?`, label: 'Reason (kept in the audit log)', required: true, confirmLabel: r.removed ? 'Restore' : 'Remove', danger: !r.removed })
    if (!reason) return
    try { await api(`/platform/data/${kind}/${r.id}/`, { body: { action: r.removed ? 'restore' : 'remove', reason } }); list.reload() } catch (e) { toast(msg(e)) }
  }
  return (
    <>
      <PageHeader title="Data management" subtitle="Records of every restaurant. Removing hides a record and keeps its history; you can always restore it." />
      <div className="chips" style={{ marginBottom: 12 }}>{KINDS.map(([id, label]) => <button key={id} className="chip" aria-pressed={kind === id} onClick={() => setKind(id)}>{label}</button>)}</div>
      <div className="form-2" style={{ marginBottom: 12 }}>
        <input className="input" placeholder="Search by name, email or phone" value={q} onChange={(e) => setQ(e.target.value)} />
        <select className="input" value={state} onChange={(e) => setState(e.target.value)}><option value="">Present and removed</option><option value="present">Present</option><option value="removed">Removed</option></select>
      </div>
      {list.error && <ErrorState message={list.error} onRetry={list.reload} />}
      <div className="card table-wrap">
        {!list.data ? <Skeleton h={100} /> : !list.data.results.length ? <Empty title="Nothing found" /> : (
          <table className="tbl"><thead><tr><th>Record</th><th>Restaurant</th><th>Status</th><th /></tr></thead><tbody>
            {list.data.results.map((r) => (
              <tr key={r.id}><td><b>{r.label}</b><div className="muted">{r.detail}</div></td><td>{r.restaurant}</td><td><span className={`badge ${r.removed ? 'suspended' : 'active'}`}>{r.removed ? 'removed' : 'present'}</span></td>
                <td style={{ display: 'flex', gap: 6 }}>{canEdit && <><button className="btn sm secondary" onClick={() => setEditing(r)}>Edit</button><button className="btn sm ghost" onClick={() => void toggle(r)}>{r.removed ? 'Restore' : 'Remove'}</button></>}</td></tr>
            ))}
          </tbody></table>
        )}
      </div>
      {editing && list.data && <EditRow kind={kind} row={editing} fields={list.data.editable} onClose={() => setEditing(null)} onSaved={() => { setEditing(null); list.reload() }} />}
    </>
  )
}

function EditRow({ kind, row, fields, onClose, onSaved }: { kind: string; row: Row; fields: string[]; onClose: () => void; onSaved: () => void }) {
  const [v, setV] = useState<Record<string, string>>(Object.fromEntries(fields.map((f) => [f, String((row as unknown as Record<string, string | undefined>)[f] ?? '')])))
  const [reason, setReason] = useState('')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  async function save() {
    setBusy(true); setError('')
    try { await api(`/platform/data/${kind}/${row.id}/`, { method: 'PATCH', body: { ...v, reason } }); onSaved() } catch (e) { setError(msg(e)) } finally { setBusy(false) }
  }
  return (
    <Modal title={`Edit ${row.label}`} onClose={onClose}>
      {error && <div className="alert error" role="alert">{error}</div>}
      {fields.map((f) => <Field key={f} label={LABELS[f] ?? f}>{(p) => f === 'phone' ? <PhoneInput {...p} value={v[f]} onChange={(e) => setV({ ...v, [f]: e.target.value })} /> : <input {...p} className="input" value={v[f]} onChange={(e) => setV({ ...v, [f]: e.target.value })} />}</Field>)}
      <Field label="Reason (kept in the audit log)">{(p) => <input {...p} className="input" maxLength={300} placeholder="Enter the reason" value={reason} onChange={(e) => setReason(e.target.value)} />}</Field>
      <button className="btn" disabled={busy || !reason.trim()} onClick={() => void save()}>{busy ? <Spinner /> : 'Save changes'}</button>
    </Modal>
  )
}
