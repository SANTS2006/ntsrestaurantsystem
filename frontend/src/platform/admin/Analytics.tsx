import { api } from '../../lib/api'
import { ErrorState, PageHeader, Skeleton, useAsync, useDocumentTitle } from '../../ui/kit'
import { formatMoney } from '../../tenant/SiteContext'

type Point = { month: string; value: string }
type Data = {
  companies: { total: number; suspended: number; deleted: number }
  subscriptions: Record<string, number>
  recurring: { monthly: string; annual: string }
  revenue: { last_30_days: string; this_month: string; all_time: string; by_month: Point[] }
  growth: { new_subscriptions_by_month: Point[] }
  health: { churned_30_days: number; churn_rate_percent: number; trial_conversion_percent: number; overdue_invoices: number; overdue_amount: string; failed_payments_30_days: number }
  upcoming: { trials_ending_7_days: number; renewals_7_days: number }
  plans: { id: number; name: string; subscribers: number; active: number; monthly_recurring: string; share: number }[]
  withdrawn: string
}

const Stat = ({ label, value, hint }: { label: string; value: string | number; hint?: string }) => (
  <div className="card"><div className="muted">{label}</div><b style={{ fontSize: '1.5rem' }}>{value}</b>{hint && <div className="muted">{hint}</div>}</div>
)

function Bars({ title, data, money }: { title: string; data: Point[]; money?: boolean }) {
  const max = Math.max(1, ...data.map((p) => Number(p.value)))
  return (
    <div className="card">
      <h2>{title}</h2>
      {data.map((p) => (
        <div key={p.month} style={{ display: 'grid', gridTemplateColumns: '70px 1fr 110px', gap: 8, alignItems: 'center', margin: '6px 0' }}>
          <span className="muted">{p.month}</span>
          <div style={{ background: 'var(--bg-soft)', borderRadius: 6, height: 12 }}><div style={{ width: `${(Number(p.value) / max) * 100}%`, background: 'var(--primary)', height: 12, borderRadius: 6 }} /></div>
          <span style={{ textAlign: 'right' }}>{money ? formatMoney(p.value) : p.value}</span>
        </div>
      ))}
    </div>
  )
}

/** Subscription business figures, all computed by the server from real subscriptions, invoices and confirmed payments. */
export default function Analytics() {
  useDocumentTitle('Analytics')
  const a = useAsync(() => api<Data>('/billing/platform/analytics/'), [])
  if (a.error) return <ErrorState message={a.error} onRetry={a.reload} />
  const d = a.data
  if (!d) return <Skeleton h={240} />
  const s = d.subscriptions
  return (
    <>
      <PageHeader title="Analytics" subtitle="Subscriptions and revenue across all restaurants." />
      <div className="grid-4" style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit,minmax(190px,1fr))', gap: 12, marginBottom: 16 }}>
        <Stat label="Monthly recurring revenue" value={formatMoney(d.recurring.monthly)} hint={`Annual ${formatMoney(d.recurring.annual)}`} />
        <Stat label="Revenue, last 30 days" value={formatMoney(d.revenue.last_30_days)} hint={`This month ${formatMoney(d.revenue.this_month)}`} />
        <Stat label="Restaurants" value={d.companies.total} hint={`${d.companies.suspended} suspended, ${d.companies.deleted} deleted`} />
        <Stat label="Paying / trial / overdue" value={`${s.active} / ${s.trialing} / ${s.past_due}`} hint={`${s.complimentary} complimentary`} />
        <Stat label="Churn, 30 days" value={`${d.health.churn_rate_percent}%`} hint={`${d.health.churned_30_days} lost`} />
        <Stat label="Trial conversion" value={`${d.health.trial_conversion_percent}%`} />
        <Stat label="Overdue invoices" value={d.health.overdue_invoices} hint={formatMoney(d.health.overdue_amount)} />
        <Stat label="Failed payments, 30 days" value={d.health.failed_payments_30_days} />
        <Stat label="Trials ending in 7 days" value={d.upcoming.trials_ending_7_days} hint={`${d.upcoming.renewals_7_days} renewals due`} />
        <Stat label="Withdrawn so far" value={formatMoney(d.withdrawn)} />
      </div>
      <div className="form-2" style={{ marginBottom: 16 }}>
        <Bars title="Revenue by month" data={d.revenue.by_month} money />
        <Bars title="New subscriptions by month" data={d.growth.new_subscriptions_by_month} />
      </div>
      <div className="card table-wrap"><h2>By plan</h2><table className="tbl"><thead><tr><th>Plan</th><th>Subscribers</th><th>Paying</th><th>Monthly</th><th>Share</th></tr></thead><tbody>
        {d.plans.map((p) => <tr key={p.id}><td>{p.name}</td><td>{p.subscribers}</td><td>{p.active}</td><td>{formatMoney(p.monthly_recurring)}</td><td>{p.share}%</td></tr>)}
      </tbody></table></div>
    </>
  )
}
