import { CheckCircle2, ExternalLink, Lock } from 'lucide-react'
import { useEffect, useState } from 'react'
import { ApiError, api } from '../../lib/api'
import { Empty, ErrorState, Modal, PageHeader, Skeleton, Spinner, useAsync, useDocumentTitle, useToast } from '../../ui/kit'
import { useSite } from '../SiteContext'

type Plan = { id: number; name: string; description: string; price: string; annual_price: string | null; interval: string; max_branches: number | null; max_users: number | null; trial_days: number; features: string[]; entitlements: Record<string, boolean> }
type Invoice = { id: number; number: string; kind: string; plan: string; interval: string; amount: string; currency: string; status: string; due_date: string; paid_at: string | null; note: string }
type Overview = {
  status: string | null; operational: boolean; reason: string | null; billing_exempt: boolean; interval: string | null; trial_ends_at: string | null; next_billing_date: string | null
  plan: Plan | null; pending_plan: Plan | null; usage: { branches: number; users: number }; limits: { branches: number | null; users: number | null }; warnings: string[]
  open_invoices: Invoice[]; plans: Plan[]; history: { event: string; from_plan: string; to_plan: string; note: string; created_at: string }[]
}
type Payment = { id: number; reference: string; invoice: string; plan: string; amount: string; currency: string; status: string; created_at: string; redirect_url: string; ussd_code: string; failure_reason: string; operational?: boolean }

const REASONS: Record<string, [string, string]> = {
  trial_expired: ['Your free trial has ended', 'Choose a plan and pay to restore access to your restaurant system.'],
  payment_overdue: ['Your subscription payment is overdue', 'Please complete your payment to restore access to your restaurant system.'],
  suspended: ['Your subscription is suspended', 'Please contact platform support to restore access.'],
  cancelled: ['Your subscription was cancelled', 'Choose a plan and pay to start again.'],
}
const day = (v: string | null) => (v ? new Date(v).toLocaleDateString() : '–')
const msg = (e: unknown) => (e instanceof ApiError ? e.message : 'Something went wrong.')

function Meter({ label, used, limit }: { label: string; used: number; limit: number | null }) {
  const share = limit ? Math.min(100, Math.round((used * 100) / limit)) : 0
  return (
    <div className="meter">
      <div className="meter-top"><b>{label}</b><span>{used} / {limit ?? 'unlimited'}</span></div>
      <div className="meter-bar" role="progressbar" aria-label={`${label} used`} aria-valuenow={share} aria-valuemin={0} aria-valuemax={100}><span className={share >= 100 ? 'full' : share >= 90 ? 'near' : ''} style={{ width: limit ? `${share}%` : '0%' }} /></div>
    </div>
  )
}

/** Plan, usage, invoices and payments. While the restaurant is inactive this is the only screen the administrator can use. */
export default function Billing({ restricted = false }: { restricted?: boolean }) {
  useDocumentTitle('Billing and plan')
  const { money } = useSite()
  const toast = useToast()
  const o = useAsync(() => api<Overview>('/billing/subscription/'), [])
  const pays = useAsync(() => api<Payment[]>('/billing/payments/'), [])
  const [yearly, setYearly] = useState(false)
  const [paying, setPaying] = useState<number | null>(null)
  const [busy, setBusy] = useState(0)
  const d = o.data
  const m = (v: string, c = 'SLE') => money(v).replace('SLE', c)

  async function choose(plan: Plan) {
    setBusy(plan.id)
    try {
      const r = await api<{ result: string; invoice: Invoice | null }>('/billing/change-plan/', { body: { plan_id: plan.id, interval: yearly ? 'year' : 'month' } })
      if (r.result === 'invoice' && r.invoice) setPaying(r.invoice.id)
      else { toast(r.result === 'scheduled' ? 'Your plan will change at the next renewal.' : 'Your plan was changed.'); o.reload() }
    } catch (e) { toast(msg(e)) } finally { setBusy(0) }
  }

  if (o.error) return <ErrorState message={o.error} onRetry={o.reload} />
  if (!d) return <Skeleton h={260} />
  const why = d.reason ? REASONS[d.reason] : null
  return (
    <>
      <PageHeader title="Billing and plan" subtitle={restricted ? 'Your restaurant system is paused until the subscription is paid. Your data is safe.' : 'Your subscription, what you use and what you have paid.'} />
      {!d.operational && why && (
        <div className="alert error pay-required" role="alert"><Lock size={22} aria-hidden /><div><b>{why[0]}</b><p>{why[1]}</p></div></div>
      )}
      {d.warnings.map((w) => <div className="alert warn" key={w}>{w}</div>)}

      <div className="grid g2" style={{ marginBottom: 16 }}>
        <div className="card">
          <h2 style={{ fontSize: '1.1rem' }}>Current plan</h2>
          <p><b style={{ fontSize: '1.4rem' }}>{d.plan?.name ?? 'No plan'}</b> <span className={`badge ${d.operational ? 'active' : 'suspended'}`}>{d.status ?? 'none'}</span></p>
          {d.billing_exempt && <p className="muted">Your subscription is complimentary.</p>}
          {d.status === 'trialing' && <p>{d.operational ? 'Free trial until' : 'Free trial ended on'} <b>{day(d.trial_ends_at)}</b>.</p>}
          {d.next_billing_date && <p>Next billing date: <b>{day(d.next_billing_date)}</b>{d.plan && <> · {m(d.interval === 'year' && d.plan.annual_price ? d.plan.annual_price : d.plan.price)} / {d.interval}</>}</p>}
          {d.pending_plan && <p className="muted">Changing to <b>{d.pending_plan.name}</b> at the next renewal.</p>}
        </div>
        <div className="card">
          <h2 style={{ fontSize: '1.1rem' }}>Usage</h2>
          <Meter label="Branches" used={d.usage.branches} limit={d.limits.branches} />
          <Meter label="Users" used={d.usage.users} limit={d.limits.users} />
          <p className="hint">Users are active staff accounts, administrators included.</p>
        </div>
      </div>

      {d.open_invoices.length > 0 && (
        <div className="card table-wrap" style={{ marginBottom: 16 }}>
          <h2 style={{ fontSize: '1.1rem', padding: '18px 20px 0' }}>Outstanding invoices</h2>
          <table className="tbl"><thead><tr><th>Invoice</th><th>For</th><th>Due</th><th>Amount</th><th /></tr></thead><tbody>
            {d.open_invoices.map((i) => <tr key={i.id}><td><b>{i.number}</b></td><td>{i.note || i.plan}</td><td>{day(i.due_date)}</td><td>{m(i.amount, i.currency)}</td><td><button className="btn sm" onClick={() => setPaying(i.id)}>Pay now</button></td></tr>)}
          </tbody></table>
        </div>
      )}

      <div className="card" style={{ marginBottom: 16 }}>
        <div className="toolbar" style={{ margin: 0 }}>
          <h2 style={{ fontSize: '1.1rem', margin: 0, flex: 1 }}>{restricted || d.status !== 'active' ? 'Choose a plan' : 'Change plan'}</h2>
          <div className="chips" role="group" aria-label="Billing interval"><button className="chip" aria-pressed={!yearly} onClick={() => setYearly(false)}>Monthly</button><button className="chip" aria-pressed={yearly} onClick={() => setYearly(true)}>Yearly</button></div>
        </div>
        <div className="grid g3" style={{ marginTop: 14 }}>
          {d.plans.map((p) => {
            const price = yearly ? (p.interval === 'year' ? p.price : p.annual_price) : (p.interval === 'month' ? p.price : null)
            const current = d.plan?.id === p.id && d.status === 'active' && (d.interval ?? 'month') === (yearly ? 'year' : 'month')
            return (
              <div className={`plan ${current ? 'featured' : ''}`} key={p.id}>
                <h3>{p.name}</h3>
                <div className="price">{price ? m(price) : '–'}<small className="muted"> / {yearly ? 'year' : 'month'}</small></div>
                <p className="muted">{p.description}</p>
                <ul className="feat-list"><li>{p.max_branches ?? 'Unlimited'} branches</li><li>{p.max_users ?? 'Unlimited'} users</li>{p.features.map((f) => <li key={f}>{f}</li>)}</ul>
                <button className="btn" disabled={!price || current || busy === p.id} onClick={() => void choose(p)}>{busy === p.id ? <Spinner /> : current ? 'Current plan' : price ? 'Choose' : 'Not offered this way'}</button>
              </div>
            )
          })}
        </div>
      </div>

      <div className="card table-wrap">
        <h2 style={{ fontSize: '1.1rem', padding: '18px 20px 0' }}>Payment history</h2>
        {!pays.data?.length ? <Empty title="No payments yet" /> : (
          <table className="tbl"><thead><tr><th>Reference</th><th>Invoice</th><th>Date</th><th>Amount</th><th>Status</th></tr></thead><tbody>
            {pays.data.map((p) => <tr key={p.id}><td><code>{p.reference}</code></td><td>{p.invoice}</td><td>{new Date(p.created_at).toLocaleString()}</td><td>{m(p.amount, p.currency)}</td><td><span className={`badge ${p.status === 'succeeded' ? 'active' : p.status === 'pending' ? '' : 'suspended'}`}>{p.status === 'succeeded' ? 'paid' : p.status}</span>{p.failure_reason && <div className="muted">{p.failure_reason}</div>}</td></tr>)}
          </tbody></table>
        )}
      </div>
      {paying !== null && <PayDialog invoiceId={paying} onClose={() => { setPaying(null); o.reload(); pays.reload() }} onPaid={() => window.location.reload()} />}
    </>
  )
}

/** Starts the payment, shows the Monime page or dial code, and follows it until the server says it is confirmed. */
function PayDialog({ invoiceId, onClose, onPaid }: { invoiceId: number; onClose: () => void; onPaid: () => void }) {
  const [p, setP] = useState<Payment | null>(null)
  const [error, setError] = useState('')
  useEffect(() => {
    let live = true
    api<Payment>('/billing/pay/', { body: { invoice_id: invoiceId } }).then((r) => live && setP(r), (e) => live && setError(msg(e)))
    return () => { live = false }
  }, [invoiceId])
  useEffect(() => {
    if (!p || p.status !== 'pending') return
    const t = setInterval(() => { api<Payment>(`/billing/payments/${p.id}/`).then((r) => { setP(r); if (r.status === 'succeeded') setTimeout(onPaid, 1800) }, () => undefined) }, 4000)
    return () => clearInterval(t)
  }, [p, onPaid])
  return (
    <Modal title="Pay your subscription" onClose={onClose}>
      {error ? <div className="alert error" role="alert">{error}</div> : !p ? <div className="center"><Spinner /> Preparing your payment…</div> : p.status === 'succeeded' ? (
        <div className="center"><CheckCircle2 size={48} color="var(--ok)" aria-hidden /><h3>Payment confirmed</h3><p>Your subscription is active again.</p></div>
      ) : p.status === 'pending' ? (
        <div className="center">
          <p>Amount to pay: <b>{p.currency} {p.amount}</b></p>
          {p.redirect_url && <a className="btn lg" href={p.redirect_url} target="_blank" rel="noopener noreferrer"><ExternalLink size={17} aria-hidden /> Open the payment page</a>}
          {p.ussd_code && <><p>Or dial this code on your phone (Orange Money or Afrimoney):</p><p className="ussd-code">{p.ussd_code}</p></>}
          <p className="pay-waiting"><Spinner /> Waiting for confirmation from the payment provider…</p>
          <p className="hint">Access returns only after the provider confirms the payment.</p>
        </div>
      ) : <div className="alert error">{p.failure_reason || 'The payment was not completed.'} <button className="btn sm" onClick={onClose}>Close</button></div>}
    </Modal>
  )
}
