import { useEffect, useState, type FormEvent } from 'react'
import { ApiError, api, type Page } from '../../lib/api'
import { Empty, ErrorState, Field, Modal, PageHeader, Skeleton, Spinner, useAsync, useDocumentTitle, useToast } from '../../ui/kit'
import { useConfirm } from '../../ui/dialogs'
import { formatMoney } from '../../tenant/SiteContext'

type PlanRow = {
  id: number; name: string; slug: string; description: string; price: string; annual_price: string | null; currency: string; interval: string; features: string[]
  trial_days: number; entitlements: Record<string, boolean>; max_branches: number | null; max_users: number | null; is_active: boolean; is_featured: boolean
  sort_order: number; status: 'active' | 'inactive' | 'archived'; subscribers: number
}
type Impact = { subscribers: number; active: number; trialing: number; past_due: number; historical_subscriptions: number; invoices: number; payments: number; price_changes: number; restaurants: number; can_delete: boolean }
type Change = { id: number; old_price: string; new_price: string; old_annual_price: string | null; new_annual_price: string | null; effective_at: string; apply_to_existing: boolean; reason: string; changed_by: string | null; created_at: string; state: string }
type Preview = { from: string; to: string; movable: number; blocked: number; subscribers: { restaurant_id: number; restaurant: string; status: string; interval: string; old_price: string; new_price: string; usage: { branches: number; users: number }; can_move: boolean; problem: string }[]; limits: { old: { branches: number | null; users: number | null }; new: { branches: number | null; users: number | null } }; features: { added: string[]; removed: string[] } }
type Perf = { plans: { id: number; name: string; status: string; subscribers: number; active: number; trialing: number; cancelled: number; complimentary: number; monthly_recurring: string; annual_recurring: string; revenue_30_days: string; upgrades: number; downgrades: number; share: number }[]; monthly_recurring_total: string }

const msg = (e: unknown) => (e instanceof ApiError ? (Object.values(e.fieldErrors())[0] ?? e.message) : 'Something went wrong.')
const errorOf = (e: unknown) => (e instanceof ApiError ? e : null)
const day = (v: string | null) => (v ? new Date(v).toLocaleDateString() : '–')
const limit = (n: number | null) => (n === null ? 'unlimited' : n)

/** Everything the platform owner does with plans: create, edit, change prices (with history), activate, archive, delete safely, migrate, compare. */
export default function PlanManager() {
  useDocumentTitle('Subscription plans')
  const toast = useToast()
  const confirm = useConfirm()
  const [tab, setTab] = useState<'plans' | 'archived' | 'performance'>('plans')
  const list = useAsync(() => api<Page<PlanRow>>('/platform/plans/', { params: { archived: tab === 'archived' ? 1 : undefined, page_size: 100 } }), [tab])
  const perf = useAsync(() => (tab === 'performance' ? api<Perf>('/billing/platform/plans/performance/') : Promise.resolve(null)), [tab])
  const [modal, setModal] = useState<{ kind: 'edit'; plan: PlanRow | null } | { kind: 'price' | 'history' | 'subscribers' | 'delete' | 'migrate'; plan: PlanRow } | null>(null)
  const rows = list.data?.results ?? []
  const reload = () => { list.reload(); perf.reload() }

  async function state(p: PlanRow, act: 'activate' | 'deactivate' | 'archive' | 'restore') {
    if (act === 'archive' && !(await confirm({ title: `Archive ${p.name}?`, message: 'New subscriptions stop. Existing subscribers, invoices and history are kept, and you can restore it later.', confirmLabel: 'Archive', danger: true }))) return
    try { await api(`/billing/platform/plans/${p.id}/${act}/`, { body: {} }); toast(`${p.name}: done.`); reload() } catch (e) { toast(msg(e)) }
  }

  return (
    <>
      <PageHeader title="Subscription plans" subtitle="Prices, limits and modules of every plan, and what happens to the restaurants on them.">
        <button className="btn" onClick={() => setModal({ kind: 'edit', plan: null })}>Add a plan</button>
      </PageHeader>
      <div className="chips" role="tablist" aria-label="Plans" style={{ marginBottom: 14 }}>
        {([['plans', 'Plans'], ['archived', 'Archived'], ['performance', 'Performance']] as const).map(([id, label]) => <button key={id} role="tab" aria-selected={tab === id} aria-pressed={tab === id} className="chip" onClick={() => setTab(id)}>{label}</button>)}
      </div>
      {tab === 'performance' ? <Performance data={perf.data} error={perf.error} reload={perf.reload} /> : (
        <>
          {list.error && <ErrorState message={list.error} onRetry={list.reload} />}
          <div className="card table-wrap">
            {list.loading && !list.data ? <Skeleton h={120} /> : !rows.length ? <Empty title={tab === 'archived' ? 'No archived plans' : 'No plans yet'} /> : (
              <table className="tbl"><thead><tr><th>Plan</th><th>Price</th><th>Limits</th><th>Trial</th><th>Subscribers</th><th>Status</th><th /></tr></thead><tbody>
                {rows.map((p) => (
                  <tr key={p.id}>
                    <td><b>{p.name}</b><div className="muted"><code>{p.slug}</code></div></td>
                    <td>{formatMoney(p.price, p.currency)} / {p.interval}{p.annual_price && <div className="muted">{formatMoney(p.annual_price, p.currency)} / year</div>}</td>
                    <td>{limit(p.max_branches)} branches<div className="muted">{limit(p.max_users)} users</div></td>
                    <td>{p.trial_days ? `${p.trial_days} days` : 'none'}</td>
                    <td>{p.subscribers}</td>
                    <td><span className={`badge ${p.status === 'active' ? 'active' : 'suspended'}`}>{p.status}</span></td>
                    <td style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }}>
                      {p.status !== 'archived' && <><button className="btn sm secondary" onClick={() => setModal({ kind: 'edit', plan: p })}>Edit</button><button className="btn sm secondary" onClick={() => setModal({ kind: 'price', plan: p })}>Change price</button></>}
                      <button className="btn sm ghost" onClick={() => setModal({ kind: 'history', plan: p })}>Price history</button>
                      <button className="btn sm ghost" onClick={() => setModal({ kind: 'subscribers', plan: p })}>Subscribers</button>
                      {p.status === 'active' && <button className="btn sm ghost" onClick={() => void state(p, 'deactivate')}>Deactivate</button>}
                      {p.status === 'inactive' && <button className="btn sm ghost" onClick={() => void state(p, 'activate')}>Activate</button>}
                      {p.status !== 'archived' ? <button className="btn sm ghost" onClick={() => void state(p, 'archive')}>Archive</button> : <button className="btn sm secondary" onClick={() => void state(p, 'restore')}>Restore</button>}
                      <button className="btn sm ghost" onClick={() => setModal({ kind: 'migrate', plan: p })}>Move subscribers</button>
                      <button className="btn sm danger" onClick={() => setModal({ kind: 'delete', plan: p })}>Delete</button>
                    </td>
                  </tr>
                ))}
              </tbody></table>
            )}
          </div>
        </>
      )}
      {modal?.kind === 'edit' && <PlanForm plan={modal.plan} onClose={() => setModal(null)} onSaved={() => { setModal(null); reload() }} />}
      {modal?.kind === 'price' && <PriceForm plan={modal.plan} onClose={() => setModal(null)} onSaved={() => { setModal(null); reload() }} />}
      {modal?.kind === 'history' && <History plan={modal.plan} onClose={() => setModal(null)} onChanged={reload} />}
      {modal?.kind === 'subscribers' && <Subscribers plan={modal.plan} onClose={() => setModal(null)} />}
      {modal?.kind === 'delete' && <DeletePlan plan={modal.plan} onClose={() => setModal(null)} onDone={() => { setModal(null); reload() }} onArchive={() => { setModal(null); void state(modal.plan, 'archive') }} />}
      {modal?.kind === 'migrate' && <Migrate plan={modal.plan} plans={rows} onClose={() => setModal(null)} onDone={() => { setModal(null); reload() }} />}
    </>
  )
}

function PlanForm({ plan, onClose, onSaved }: { plan: PlanRow | null; onClose: () => void; onSaved: () => void }) {
  const features = useAsync(() => api<{ code: string; label: string }[]>('/billing/features/'), [])
  const [v, setV] = useState({
    name: plan?.name ?? '', slug: plan?.slug ?? '', description: plan?.description ?? '', price: plan?.price ?? '', annual_price: plan?.annual_price ?? '', interval: plan?.interval ?? 'month',
    max_branches: plan?.max_branches?.toString() ?? '', max_users: plan?.max_users?.toString() ?? '', trial_days: String(plan?.trial_days ?? 14), features: (plan?.features ?? []).join('\n'),
    is_featured: plan?.is_featured ?? false, sort_order: String(plan?.sort_order ?? 0),
  })
  const [ent, setEnt] = useState<Record<string, boolean>>(plan?.entitlements ?? {})
  const [errors, setErrors] = useState<Record<string, string>>({})
  const [busy, setBusy] = useState(false)
  const set = (k: keyof typeof v) => (e: { target: { value: string } }) => setV({ ...v, [k]: e.target.value })
  async function save(e: FormEvent) {
    e.preventDefault()
    setBusy(true); setErrors({})
    const body: Record<string, unknown> = {
      name: v.name, slug: v.slug, description: v.description, interval: v.interval, max_branches: v.max_branches ? Number(v.max_branches) : null, max_users: v.max_users ? Number(v.max_users) : null,
      trial_days: Number(v.trial_days || 0), entitlements: ent, features: v.features.split('\n').map((x) => x.trim()).filter(Boolean), is_featured: v.is_featured, sort_order: Number(v.sort_order || 0),
    }
    if (!plan) Object.assign(body, { price: v.price, annual_price: v.annual_price || null })
    try { await api(plan ? `/platform/plans/${plan.id}/` : '/platform/plans/', { method: plan ? 'PATCH' : 'POST', body }); onSaved() } catch (err) { setErrors(err instanceof ApiError ? { ...err.fieldErrors(), form: err.message } : { form: 'Error' }) } finally { setBusy(false) }
  }
  const text = (k: keyof typeof v, label: string, extra: { hint?: string; disabled?: boolean; ph?: string } = {}) => (
    <Field label={label} error={errors[k]} hint={extra.hint}>{(p) => <input {...p} className="input" disabled={extra.disabled} placeholder={extra.ph ?? `Enter ${label.toLowerCase()}`} value={String(v[k])} onChange={set(k)} />}</Field>
  )
  return (
    <Modal title={plan ? `Edit ${plan.name}` : 'Add a plan'} onClose={onClose}>
      <form onSubmit={save} noValidate>
        {errors.form && !Object.keys(errors).some((k) => k !== 'form') && <div className="alert error" role="alert">{errors.form}</div>}
        <div className="form-2">
          {text('name', 'Name')}{text('slug', 'Plan code', { hint: 'Letters, digits and hyphens. Cannot change once used.' })}
          {plan ? <p className="hint">Prices change under “Change price”, which keeps the history and protects current subscribers.</p> : <>{text('price', 'Price (SLE)', { ph: 'e.g. 250.00' })}{text('annual_price', 'Yearly price (optional)')}</>}
          <Field label="Billing interval of the price" error={errors.interval}>{(p) => <select {...p} className="input" value={v.interval} onChange={set('interval')}><option value="month">Monthly</option><option value="year">Yearly</option></select>}</Field>
          {text('max_branches', 'Maximum branches', { hint: 'Empty = unlimited.' })}{text('max_users', 'Maximum users', { hint: 'Active staff, administrators included.' })}
          {text('trial_days', 'Free trial (days)', { hint: '0 = no trial.' })}{text('sort_order', 'Order in lists')}
        </div>
        {text('description', 'Description')}
        <Field label="Features shown to customers (one per line)" error={errors.features}>{(p) => <textarea {...p} className="input" rows={3} value={v.features} onChange={set('features')} />}</Field>
        <fieldset className="list-editor"><legend>Included modules</legend>
          <p className="hint">Tick nothing to include everything.</p>
          {(features.data ?? []).map((x) => <label key={x.code} style={{ display: 'block' }}><input type="checkbox" checked={!!ent[x.code]} onChange={(e) => setEnt({ ...ent, [x.code]: e.target.checked })} /> {x.label}</label>)}
          {errors.entitlements && <p className="err">{errors.entitlements}</p>}
        </fieldset>
        <label className="consent"><input type="checkbox" checked={v.is_featured} onChange={(e) => setV({ ...v, is_featured: e.target.checked })} /> <span>Recommended (highlighted)</span></label>
        <button className="btn" style={{ marginTop: 12 }} disabled={busy}>{busy ? <Spinner /> : plan ? 'Save changes' : 'Create plan'}</button>
      </form>
    </Modal>
  )
}

function PriceForm({ plan, onClose, onSaved }: { plan: PlanRow; onClose: () => void; onSaved: () => void }) {
  const toast = useToast()
  const impact = useAsync(() => api<Impact>(`/billing/platform/plans/${plan.id}/impact/`), [plan.id])
  const [v, setV] = useState({ price: plan.price, annual_price: plan.annual_price ?? '', effective_at: '', apply_to_existing: false, reason: '', confirm: false })
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const paying = impact.data?.active ?? 0
  async function save(e: FormEvent) {
    e.preventDefault()
    setBusy(true); setError('')
    try {
      await api(`/billing/platform/plans/${plan.id}/price/`, { body: { price: v.price, annual_price: v.annual_price || null, effective_at: v.effective_at ? new Date(v.effective_at).toISOString() : null, apply_to_existing: v.apply_to_existing, reason: v.reason, confirm: v.confirm } })
      toast(v.effective_at ? 'Price change scheduled.' : 'Price changed.'); onSaved()
    } catch (err) { setError(msg(err)) } finally { setBusy(false) }
  }
  return (
    <Modal title={`Change the price of ${plan.name}`} onClose={onClose}>
      <form onSubmit={save} noValidate>
        {error && <div className="alert error" role="alert">{error}</div>}
        <p className="muted">Now: {formatMoney(plan.price, plan.currency)} / {plan.interval}{plan.annual_price ? ` · ${formatMoney(plan.annual_price, plan.currency)} / year` : ''}. New subscribers pay the new price from the effective date. Invoices already issued never change.</p>
        <div className="form-2">
          <Field label={`New price per ${plan.interval}`}>{(p) => <input {...p} className="input" inputMode="decimal" value={v.price} onChange={(e) => setV({ ...v, price: e.target.value })} />}</Field>
          <Field label="New yearly price (optional)">{(p) => <input {...p} className="input" inputMode="decimal" value={v.annual_price} onChange={(e) => setV({ ...v, annual_price: e.target.value })} />}</Field>
        </div>
        <Field label="Effective from (empty = now)">{(p) => <input {...p} className="input" type="datetime-local" value={v.effective_at} onChange={(e) => setV({ ...v, effective_at: e.target.value })} />}</Field>
        <Field label="Reason (kept in the history)">{(p) => <input {...p} className="input" maxLength={300} placeholder="Enter the reason for the change" value={v.reason} onChange={(e) => setV({ ...v, reason: e.target.value })} />}</Field>
        {paying > 0 && (
          <div className="alert warn">
            <b>{paying} restaurant{paying > 1 ? 's are' : ' is'} paying for this plan.</b> They keep the price they agreed unless you move them.
            <label className="consent"><input type="checkbox" checked={v.apply_to_existing} onChange={(e) => setV({ ...v, apply_to_existing: e.target.checked })} /> <span>Move them to the new price at their next renewal after the effective date (needs at least 14 days’ notice; they are told in advance).</span></label>
            <label className="consent"><input type="checkbox" checked={v.confirm} onChange={(e) => setV({ ...v, confirm: e.target.checked })} /> <span>I understand this affects restaurants that are already subscribed.</span></label>
          </div>
        )}
        <button className="btn" disabled={busy || !v.reason.trim() || (paying > 0 && !v.confirm)}>{busy ? <Spinner /> : 'Save the new price'}</button>
      </form>
    </Modal>
  )
}

function History({ plan, onClose, onChanged }: { plan: PlanRow; onClose: () => void; onChanged: () => void }) {
  const toast = useToast()
  const h = useAsync(() => api<Change[]>(`/billing/platform/plans/${plan.id}/pricing-history/`), [plan.id])
  async function cancel(c: Change) {
    try { await api(`/billing/platform/plans/${plan.id}/price-changes/${c.id}/cancel/`, { body: {} }); toast('Scheduled change cancelled.'); h.reload(); onChanged() } catch (e) { toast(msg(e)) }
  }
  return (
    <Modal title={`Price history: ${plan.name}`} onClose={onClose}>
      {!h.data ? <Skeleton h={100} /> : !h.data.length ? <Empty title="The price has never changed" /> : (
        <div className="table-wrap"><table className="tbl"><thead><tr><th>Changed</th><th>From → to</th><th>Effective</th><th>By</th><th>Reason</th><th /></tr></thead><tbody>
          {h.data.map((c) => <tr key={c.id}><td>{day(c.created_at)}</td><td>{c.old_price} → <b>{c.new_price}</b>{c.new_annual_price && <div className="muted">year: {c.old_annual_price ?? '–'} → {c.new_annual_price}</div>}</td>
            <td>{day(c.effective_at)}<div className="muted">{c.state}{c.apply_to_existing ? ' · includes current subscribers' : ''}</div></td><td>{c.changed_by ?? '–'}</td><td>{c.reason}</td>
            <td>{c.state === 'scheduled' && <button className="btn sm secondary" onClick={() => void cancel(c)}>Cancel</button>}</td></tr>)}
        </tbody></table></div>
      )}
    </Modal>
  )
}

function Subscribers({ plan, onClose }: { plan: PlanRow; onClose: () => void }) {
  const s = useAsync(() => api<{ restaurant: string; slug: string; status: string; interval: string; agreed_price: string | null; pending_plan: string | null; period_end: string | null; complimentary: boolean; usage: { branches: number; users: number } }[]>(`/billing/platform/plans/${plan.id}/subscribers/`), [plan.id])
  return (
    <Modal title={`Subscribers of ${plan.name}`} onClose={onClose}>
      {!s.data ? <Skeleton h={100} /> : !s.data.length ? <Empty title="Nobody is on this plan" /> : (
        <div className="table-wrap"><table className="tbl"><thead><tr><th>Restaurant</th><th>Status</th><th>Agreed price</th><th>Until</th><th>Usage</th></tr></thead><tbody>
          {s.data.map((r) => <tr key={r.slug}><td><b>{r.restaurant}</b>{r.complimentary && <div className="muted">complimentary</div>}</td><td>{r.status.replace('_', ' ')}<div className="muted">{r.interval}ly{r.pending_plan ? ` · moving to ${r.pending_plan}` : ''}</div></td><td>{r.agreed_price ?? 'current price'}</td><td>{day(r.period_end)}</td><td>{r.usage.branches} branches, {r.usage.users} users</td></tr>)}
        </tbody></table></div>
      )}
    </Modal>
  )
}

function DeletePlan({ plan, onClose, onDone, onArchive }: { plan: PlanRow; onClose: () => void; onDone: () => void; onArchive: () => void }) {
  const toast = useToast()
  const impact = useAsync(() => api<Impact>(`/billing/platform/plans/${plan.id}/impact/`), [plan.id])
  const [typed, setTyped] = useState('')
  const [busy, setBusy] = useState(false)
  const i = impact.data
  async function remove() {
    setBusy(true)
    try { await api(`/platform/plans/${plan.id}/`, { method: 'DELETE', body: { confirm: typed } }); toast('Plan deleted.'); onDone() } catch (e) { toast(errorOf(e)?.message ?? 'Could not delete.') } finally { setBusy(false) }
  }
  return (
    <Modal title={`Delete ${plan.name}?`} onClose={onClose}>
      <p>Plan <b>{plan.name}</b> (<code>{plan.slug}</code>)</p>
      {!i ? <Skeleton h={80} /> : (
        <>
          <ul className="feed">
            <li><span className="dot" /><span>{i.subscribers} current subscriber(s): {i.active} paying, {i.trialing} on trial, {i.past_due} overdue</span></li>
            <li><span className="dot" /><span>{i.historical_subscriptions} past subscription(s), {i.invoices} invoice(s), {i.payments} payment(s), {i.price_changes} price change(s)</span></li>
          </ul>
          {i.can_delete ? (
            <>
              <p>Nothing depends on this plan, so it can be deleted for good. This cannot be undone.</p>
              <Field label={`Type ${plan.slug} to confirm`}>{(p) => <input {...p} className="input" value={typed} onChange={(e) => setTyped(e.target.value)} />}</Field>
              <button className="btn danger" disabled={busy || typed !== plan.slug} onClick={() => void remove()}>{busy ? <Spinner /> : 'Delete the plan permanently'}</button>
            </>
          ) : (
            <>
              <div className="alert warn">This plan has subscribers, invoices or price history, so it cannot be deleted: that would break financial records. <b>Archive it instead</b>: no new subscriptions, everything kept, and existing subscribers continue. You can also move them to another plan.</div>
              <button className="btn" onClick={onArchive}>Archive this plan</button>
            </>
          )}
        </>
      )}
    </Modal>
  )
}

function Migrate({ plan, plans, onClose, onDone }: { plan: PlanRow; plans: PlanRow[]; onClose: () => void; onDone: () => void }) {
  const toast = useToast()
  const targets = plans.filter((p) => p.id !== plan.id && p.status === 'active')
  const [to, setTo] = useState(targets[0]?.id ?? 0)
  const [mode, setMode] = useState<'at_renewal' | 'now'>('at_renewal')
  const [reason, setReason] = useState('')
  const [preview, setPreview] = useState<Preview | null>(null)
  const [busy, setBusy] = useState(false)
  useEffect(() => { setPreview(null) }, [to, mode])
  async function run(dry: boolean) {
    setBusy(true)
    try {
      const r = await api<Preview & { moved?: number }>(`/billing/platform/plans/${plan.id}/migrate/`, { body: { to_plan_id: to, mode, preview: dry, reason } })
      if (dry) setPreview(r); else { toast(`${r.moved} subscriber(s) moved.`); onDone() }
    } catch (e) { toast(msg(e)) } finally { setBusy(false) }
  }
  return (
    <Modal title={`Move subscribers of ${plan.name}`} onClose={onClose}>
      {!targets.length ? <Empty title="No active plan to move them to" /> : (
        <>
          <div className="form-2">
            <Field label="Replacement plan">{(p) => <select {...p} className="input" value={to} onChange={(e) => setTo(Number(e.target.value))}>{targets.map((t) => <option key={t.id} value={t.id}>{t.name}</option>)}</select>}</Field>
            <Field label="When">{(p) => <select {...p} className="input" value={mode} onChange={(e) => setMode(e.target.value as 'now' | 'at_renewal')}><option value="at_renewal">At each restaurant’s next renewal</option><option value="now">Now (no refund or extra charge)</option></select>}</Field>
          </div>
          <button className="btn secondary" disabled={busy} onClick={() => void run(true)}>{busy && !preview ? <Spinner /> : 'Preview the impact'}</button>
          {preview && (
            <>
              <p style={{ marginTop: 12 }}><b>{preview.movable}</b> can move, <b>{preview.blocked}</b> cannot yet. Limits: {limit(preview.limits.old.branches)} → {limit(preview.limits.new.branches)} branches, {limit(preview.limits.old.users)} → {limit(preview.limits.new.users)} users.
                {preview.features.removed.length > 0 && <> Modules lost: {preview.features.removed.join(', ')}.</>}{preview.features.added.length > 0 && <> Modules gained: {preview.features.added.join(', ')}.</>}</p>
              <div className="table-wrap"><table className="tbl"><thead><tr><th>Restaurant</th><th>Price</th><th>Usage</th><th /></tr></thead><tbody>
                {preview.subscribers.map((r) => <tr key={r.restaurant_id}><td>{r.restaurant}<div className="muted">{r.status}, {r.interval}ly</div></td><td>{r.old_price || '–'} → {r.new_price || '–'}</td><td>{r.usage.branches} branches, {r.usage.users} users</td><td>{r.can_move ? <span className="badge active">will move</span> : <span className="muted">{r.problem}</span>}</td></tr>)}
              </tbody></table></div>
              <Field label="Reason (kept in the audit log)">{(p) => <input {...p} className="input" maxLength={300} value={reason} onChange={(e) => setReason(e.target.value)} />}</Field>
              <p className="hint">Nothing is deleted: branches, users and data stay as they are. Restaurants that do not fit stay on the old plan until they do.</p>
              <button className="btn" disabled={busy || !reason.trim() || !preview.movable} onClick={() => void run(false)}>{busy ? <Spinner /> : `Move ${preview.movable} subscriber(s)`}</button>
            </>
          )}
        </>
      )}
    </Modal>
  )
}

function Performance({ data, error, reload }: { data: Perf | null; error: string | null; reload: () => void }) {
  if (error) return <ErrorState message={error} onRetry={reload} />
  if (!data) return <Skeleton h={160} />
  return (
    <>
      <div className="card" style={{ marginBottom: 12 }}><div className="muted">Monthly recurring revenue (paying subscriptions, yearly ones counted per month)</div><b style={{ fontSize: '1.5rem' }}>{formatMoney(data.monthly_recurring_total)}</b></div>
      <div className="card table-wrap"><table className="tbl"><thead><tr><th>Plan</th><th>Subscribers</th><th>Paying</th><th>Trials</th><th>Monthly</th><th>Yearly (×12)</th><th>Last 30 days paid</th><th>Upgrades</th><th>Downgrades</th><th>Cancelled</th><th>Share</th></tr></thead><tbody>
        {data.plans.map((p) => <tr key={p.id}><td><b>{p.name}</b><div className="muted">{p.status}</div></td><td>{p.subscribers}</td><td>{p.active}{p.complimentary > 0 && <div className="muted">+{p.complimentary} free</div>}</td><td>{p.trialing}</td><td>{formatMoney(p.monthly_recurring)}</td><td>{formatMoney(p.annual_recurring)}</td><td>{formatMoney(p.revenue_30_days)}</td><td>{p.upgrades}</td><td>{p.downgrades}</td><td>{p.cancelled}</td><td>{p.share}%</td></tr>)}
      </tbody></table></div>
    </>
  )
}
