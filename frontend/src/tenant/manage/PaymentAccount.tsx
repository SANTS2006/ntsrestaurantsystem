import { useState, type FormEvent } from 'react'
import { ApiError, api } from '../../lib/api'
import { Empty, ErrorState, Field, PageHeader, Skeleton, Spinner, useAsync, useDocumentTitle, useToast } from '../../ui/kit'
import { formatMoney } from '../SiteContext'

type Account = { configured: boolean; is_active: boolean; space_id?: string; token_hint?: string; webhook_secret_set?: boolean; webhook_url?: string; verified_at?: string | null; financial_account_id?: string; rotated_at?: string | null }
type Row = { id: number; reference: string; amount: string; account: string; account_name: string; provider_id: string; status: string; failure_message: string; requested_at: string; completed_at: string | null; requested_by: string | null }
type Data = { balance: string | null; withdrawals: Row[] }

const msg = (e: unknown) => (e instanceof ApiError ? (Object.values(e.fieldErrors())[0] ?? e.message) : 'Something went wrong.')
const LABEL: Record<string, string> = { requested: 'Sending…', processing: 'Processing', completed: 'Completed', failed: 'Failed' }

/** The restaurant's own Monime account (write-only secrets) and the money it takes out of it. */
export default function PaymentAccount() {
  useDocumentTitle('Payments and withdrawals')
  const toast = useToast()
  const acc = useAsync(() => api<Account>('/payments/account/'), [])
  const [v, setV] = useState({ space_id: '', access_token: '', webhook_secret: '', financial_account_id: '' })
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const a = acc.data
  async function save(e: FormEvent) {
    e.preventDefault()
    setBusy(true); setError('')
    const body: Record<string, string> = {}
    for (const [k, val] of Object.entries(v)) if (val.trim()) body[k] = val.trim()
    try { await api('/payments/account/', { method: 'PUT', body }); toast('Monime account saved and checked.'); setV({ space_id: '', access_token: '', webhook_secret: '', financial_account_id: '' }); acc.reload() } catch (err) { setError(msg(err)) } finally { setBusy(false) }
  }
  async function toggle() {
    try { await api('/payments/account/', { method: 'PUT', body: { is_active: !a?.is_active } }); acc.reload() } catch (err) { toast(msg(err)) }
  }
  return (
    <>
      <PageHeader title="Payments and withdrawals" subtitle="Customers pay into your own Monime account. You withdraw from it here." />
      {acc.error && <ErrorState message={acc.error} onRetry={acc.reload} />}
      {!a ? <Skeleton h={160} /> : (
        <div className="card" style={{ marginBottom: 16 }}>
          <h2>Your Monime account</h2>
          {a.configured ? (
            <p>Connected to space <b>{a.space_id}</b>, token <code>{a.token_hint}</code>. {a.verified_at ? `Checked ${new Date(a.verified_at).toLocaleString()}.` : 'Not checked yet.'} Online payments are <b>{a.is_active ? 'on' : 'off'}</b>. <button className="btn sm secondary" onClick={() => void toggle()}>{a.is_active ? 'Turn off' : 'Turn on'}</button></p>
          ) : <p className="muted">Not connected. Online payments stay off until you connect your own Monime account.</p>}
          {a.configured && a.webhook_url && <Field label="Webhook address to enter in Monime (Developer, Webhooks)">{(p) => <input {...p} className="input" readOnly value={a.webhook_url} onFocus={(e) => e.currentTarget.select()} />}</Field>}
          <form onSubmit={save} noValidate>
            {error && <div className="alert error" role="alert">{error}</div>}
            <div className="form-2">
              <Field label="Space ID">{(p) => <input {...p} className="input" autoComplete="off" placeholder={a.configured ? 'Leave empty to keep' : 'Enter your Monime space ID'} value={v.space_id} onChange={(e) => setV({ ...v, space_id: e.target.value })} />}</Field>
              <Field label="Access token" hint="Never shown again after saving.">{(p) => <input {...p} className="input" type="password" autoComplete="new-password" placeholder={a.configured ? 'Leave empty to keep' : 'Enter your access token'} value={v.access_token} onChange={(e) => setV({ ...v, access_token: e.target.value })} />}</Field>
              <Field label="Webhook secret" hint="From the webhook you create in Monime.">{(p) => <input {...p} className="input" type="password" autoComplete="new-password" placeholder={a.webhook_secret_set ? 'Leave empty to keep' : 'Enter the webhook secret'} value={v.webhook_secret} onChange={(e) => setV({ ...v, webhook_secret: e.target.value })} />}</Field>
              <Field label="Account to withdraw from (optional)" hint="A Monime financial account id; empty uses the main account.">{(p) => <input {...p} className="input" autoComplete="off" placeholder="Enter the account id" value={v.financial_account_id} onChange={(e) => setV({ ...v, financial_account_id: e.target.value })} />}</Field>
            </div>
            <button className="btn" disabled={busy}>{busy ? <Spinner /> : a.configured ? 'Update and check' : 'Connect and check'}</button>
          </form>
        </div>
      )}
      {a?.configured && <WithdrawalsPanel base="/payments/withdrawals/" />}
    </>
  )
}

/** Balance, new withdrawal and history. Used for a restaurant and, with another base, for the platform. */
export function WithdrawalsPanel({ base }: { base: string }) {
  const toast = useToast()
  const d = useAsync(() => api<Data>(base), [base])
  const [v, setV] = useState({ amount: '', provider_id: '', account_number: '', account_name: '', note: '' })
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  async function submit(e: FormEvent) {
    e.preventDefault()
    setBusy(true); setError('')
    try { await api(base, { body: v }); toast('Withdrawal sent to Monime. It is complete when Monime confirms it.'); setV({ ...v, amount: '', account_number: '' }); d.reload() } catch (err) { setError(msg(err)) } finally { setBusy(false) }
  }
  async function refresh(r: Row) {
    try { await api(`${base}${r.id}/refresh/`, { body: {} }); d.reload() } catch (err) { toast(msg(err)) }
  }
  const set = (k: keyof typeof v) => (e: { target: { value: string } }) => setV({ ...v, [k]: e.target.value })
  return (
    <>
      <div className="card" style={{ marginBottom: 16 }}>
        <h2>Withdraw</h2>
        <p>Available now: <b>{!d.data ? '…' : d.data.balance === null ? 'could not be read' : formatMoney(d.data.balance)}</b></p>
        <form onSubmit={submit} noValidate>
          {error && <div className="alert error" role="alert">{error}</div>}
          <div className="form-2">
            <Field label="Amount (SLE)">{(p) => <input {...p} className="input" inputMode="decimal" placeholder="Enter the amount" value={v.amount} onChange={set('amount')} />}</Field>
            <Field label="Bank code" hint="The Monime bank code, for example slb001.">{(p) => <input {...p} className="input" autoComplete="off" placeholder="Enter the bank code" value={v.provider_id} onChange={set('provider_id')} />}</Field>
            <Field label="Account number">{(p) => <input {...p} className="input" inputMode="numeric" autoComplete="off" placeholder="Enter the account number" value={v.account_number} onChange={set('account_number')} />}</Field>
            <Field label="Account name (for your records)">{(p) => <input {...p} className="input" placeholder="Enter the account name" value={v.account_name} onChange={set('account_name')} />}</Field>
          </div>
          <button className="btn" disabled={busy || !v.amount || !v.account_number || !v.provider_id}>{busy ? <Spinner /> : 'Withdraw'}</button>
        </form>
      </div>
      <div className="card table-wrap">
        {!d.data ? <Skeleton h={80} /> : !d.data.withdrawals.length ? <Empty title="No withdrawals yet" /> : (
          <table className="tbl"><thead><tr><th>Date</th><th>Amount</th><th>To</th><th>Status</th><th /></tr></thead><tbody>
            {d.data.withdrawals.map((r) => (
              <tr key={r.id}><td>{new Date(r.requested_at).toLocaleString()}<div className="muted">{r.requested_by}</div></td><td>{formatMoney(r.amount)}</td><td>{r.provider_id} {r.account}<div className="muted">{r.account_name}</div></td>
                <td><span className={`badge ${r.status === 'completed' ? 'active' : r.status === 'failed' ? 'suspended' : ''}`}>{LABEL[r.status] ?? r.status}</span>{r.failure_message && <div className="muted">{r.failure_message}</div>}</td>
                <td>{(r.status === 'processing' || r.status === 'requested') && <button className="btn sm secondary" onClick={() => void refresh(r)}>Check status</button>}</td></tr>
            ))}
          </tbody></table>
        )}
      </div>
    </>
  )
}
