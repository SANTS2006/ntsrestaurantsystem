import { Download } from 'lucide-react'
import { useState } from 'react'
import { ApiError, api, downloadFile, type Page } from '../../lib/api'
import { Empty, ErrorState, PageHeader, Pager, SearchInput, Skeleton, useAsync, useDocumentTitle, useToast } from '../../ui/kit'
import { usePrompt } from '../../ui/dialogs'
import { formatMoney } from '../../tenant/SiteContext'

type Row = { restaurant_id: number; restaurant: string; slug: string; plan: string | null; status: string; interval: string; operational: boolean; billing_exempt: boolean; trial_ends_at: string | null; period_end: string | null; last_paid_at: string | null; branches: number; users: number; max_branches: number | null; max_users: number | null; open_invoices: number }
type Pay = { id: number; reference: string; restaurant: string; plan: string; kind: string; interval: string; invoice: string; amount: string; currency: string; status: string; provider: string; provider_ref: string; created_at: string; confirmed_at: string | null }
const STATUSES = ['trialing', 'active', 'past_due', 'suspended', 'expired', 'cancelled']
const day = (v: string | null) => (v ? new Date(v).toLocaleDateString() : '–')
const msg = (e: unknown) => (e instanceof ApiError ? (Object.values(e.fieldErrors())[0] ?? e.message) : 'Something went wrong.')

/** Every restaurant's subscription and every subscription payment, with the platform owner's manual actions. */
export default function Subscriptions() {
  useDocumentTitle('Subscriptions')
  const [tab, setTab] = useState<'restaurants' | 'payments'>('restaurants')
  return (
    <>
      <PageHeader title="Subscriptions" subtitle="Plans in use, payments received, and who is blocked for non-payment." />
      <div className="chips" role="tablist" aria-label="Section" style={{ marginBottom: 14 }}>
        <button role="tab" aria-selected={tab === 'restaurants'} aria-pressed={tab === 'restaurants'} className="chip" onClick={() => setTab('restaurants')}>Restaurants</button>
        <button role="tab" aria-selected={tab === 'payments'} aria-pressed={tab === 'payments'} className="chip" onClick={() => setTab('payments')}>Subscription payments</button>
      </div>
      {tab === 'restaurants' ? <Restaurants /> : <Payments />}
    </>
  )
}

function Restaurants() {
  const prompt = usePrompt()
  const toast = useToast()
  const [q, setQ] = useState('')
  const [status, setStatus] = useState('')
  const [page, setPage] = useState(1)
  const list = useAsync(() => api<Page<Row>>('/billing/platform/subscriptions/', { params: { q, status, page } }), [q, status, page])

  async function act(r: Row, action: string, label: string, extra: Record<string, unknown> = {}) {
    const reason = (await prompt({ title: `${label}: ${r.restaurant}`, label: 'Reason (kept in the audit log)', required: true, danger: action === 'suspend', confirmLabel: label })) ?? ''
    if (!reason) return
    try { await api(`/billing/platform/subscriptions/${r.restaurant_id}/`, { body: { action, reason, ...extra } }); toast(`${label}: done.`); list.reload() } catch (e) { toast(msg(e)) }
  }
  return (
    <>
      <div className="toolbar">
        <SearchInput value={q} onChange={(v) => { setQ(v); setPage(1) }} placeholder="Restaurant name or slug" label="Search restaurants" />
        <select className="input" style={{ maxWidth: 180 }} aria-label="Filter by status" value={status} onChange={(e) => { setStatus(e.target.value); setPage(1) }}><option value="">All statuses</option>{STATUSES.map((s) => <option key={s} value={s}>{s.replace('_', ' ')}</option>)}</select>
      </div>
      {list.error && <ErrorState message={list.error} onRetry={list.reload} />}
      <div className="card table-wrap">
        {list.loading && !list.data ? <Skeleton h={140} /> : !list.data?.results.length ? <Empty title="No subscriptions found" /> : (
          <table className="tbl"><thead><tr><th>Restaurant</th><th>Plan</th><th>Status</th><th>Until</th><th>Branches</th><th>Users</th><th /></tr></thead><tbody>
            {list.data.results.map((r) => (
              <tr key={r.restaurant_id}>
                <td><b>{r.restaurant}</b><div className="muted">{r.slug}{r.billing_exempt ? ' · complimentary' : ''}</div></td>
                <td>{r.plan ?? '–'}<div className="muted">{r.interval}ly</div></td>
                <td><span className={`badge ${r.operational ? 'active' : 'suspended'}`}>{r.status.replace('_', ' ')}</span>{r.open_invoices > 0 && <div className="muted">{r.open_invoices} open invoice{r.open_invoices > 1 ? 's' : ''}</div>}</td>
                <td>{r.status === 'trialing' ? `Trial ${day(r.trial_ends_at)}` : day(r.period_end)}</td>
                <td>{r.branches}{r.max_branches ? ` / ${r.max_branches}` : ''}</td><td>{r.users}{r.max_users ? ` / ${r.max_users}` : ''}</td>
                <td style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }}>
                  {r.operational ? <button className="btn sm danger" onClick={() => void act(r, 'suspend', 'Suspend')}>Suspend</button> : <button className="btn sm" onClick={() => void act(r, 'activate', 'Reactivate')}>Reactivate</button>}
                  {!r.last_paid_at && <button className="btn sm secondary" onClick={() => void act(r, 'extend_trial', 'Extend trial', { days: 7 })}>+7 days trial</button>}
                  <button className="btn sm secondary" onClick={() => void act(r, 'set_exempt', r.billing_exempt ? 'Start billing' : 'Make complimentary', { exempt: !r.billing_exempt })}>{r.billing_exempt ? 'Start billing' : 'Complimentary'}</button>
                </td>
              </tr>
            ))}
          </tbody></table>
        )}
      </div>
      {list.data && <Pager page={page} hasPrev={!!list.data.previous} hasNext={!!list.data.next} onPage={setPage} total={list.data.count} />}
    </>
  )
}

function Payments() {
  const toast = useToast()
  const [q, setQ] = useState('')
  const [f, setF] = useState({ status: '', interval: '', kind: '', from: '', to: '' })
  const [page, setPage] = useState(1)
  const params = { q, ...f, page }
  const list = useAsync(() => api<Page<Pay>>('/billing/platform/payments/', { params }), [q, f.status, f.interval, f.kind, f.from, f.to, page])
  const set = (k: keyof typeof f) => (e: { target: { value: string } }) => { setF({ ...f, [k]: e.target.value }); setPage(1) }
  const query = new URLSearchParams(Object.entries({ q, ...f }).filter(([, v]) => v) as [string, string][]).toString()
  return (
    <>
      <div className="toolbar">
        <SearchInput value={q} onChange={(v) => { setQ(v); setPage(1) }} placeholder="Reference, restaurant or invoice" label="Search payments" />
        <select className="input" style={{ maxWidth: 150 }} aria-label="Status" value={f.status} onChange={set('status')}><option value="">Any status</option><option value="pending">Pending</option><option value="succeeded">Successful</option><option value="failed">Failed</option><option value="refunded">Refunded</option></select>
        <select className="input" style={{ maxWidth: 140 }} aria-label="Billing interval" value={f.interval} onChange={set('interval')}><option value="">Any interval</option><option value="month">Monthly</option><option value="year">Yearly</option></select>
        <select className="input" style={{ maxWidth: 150 }} aria-label="Payment type" value={f.kind} onChange={set('kind')}><option value="">Any type</option><option value="initial">Start</option><option value="renewal">Renewal</option><option value="upgrade">Upgrade</option></select>
        <label>From <input className="input" style={{ width: 150 }} type="date" value={f.from} onChange={set('from')} /></label>
        <label>To <input className="input" style={{ width: 150 }} type="date" value={f.to} onChange={set('to')} /></label>
        <button className="btn sm secondary" onClick={() => downloadFile(`/billing/platform/payments/?export=csv&${query}`, 'subscription-payments.csv').catch(() => toast('Export failed.'))}><Download size={14} aria-hidden /> CSV</button>
      </div>
      {list.error && <ErrorState message={list.error} onRetry={list.reload} />}
      <div className="card table-wrap">
        {list.loading && !list.data ? <Skeleton h={140} /> : !list.data?.results.length ? <Empty title="No payments found" /> : (
          <table className="tbl"><thead><tr><th>Reference</th><th>Restaurant</th><th>Plan</th><th>Type</th><th>Amount</th><th>Provider reference</th><th>Date</th><th>Status</th></tr></thead><tbody>
            {list.data.results.map((p) => <tr key={p.id}><td><code>{p.reference}</code><div className="muted">{p.invoice}</div></td><td>{p.restaurant}</td><td>{p.plan}<div className="muted">{p.interval}ly</div></td><td>{p.kind}</td><td>{formatMoney(p.amount, p.currency)}</td><td>{p.provider_ref || '–'}<div className="muted">{p.provider}</div></td><td>{new Date(p.created_at).toLocaleString()}</td><td><span className={`badge ${p.status === 'succeeded' ? 'active' : p.status === 'pending' ? '' : 'suspended'}`}>{p.status === 'succeeded' ? 'paid' : p.status}</span></td></tr>)}
          </tbody></table>
        )}
      </div>
      {list.data && <Pager page={page} hasPrev={!!list.data.previous} hasNext={!!list.data.next} onPage={setPage} total={list.data.count} />}
    </>
  )
}
