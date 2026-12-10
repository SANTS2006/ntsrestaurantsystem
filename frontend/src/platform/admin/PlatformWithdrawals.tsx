import { PageHeader, useDocumentTitle } from '../../ui/kit'
import { WithdrawalsPanel } from '../../tenant/manage/PaymentAccount'

/** Withdrawals from the platform's own Monime account (subscription revenue). Restaurants' money is never here. */
export default function PlatformWithdrawals() {
  useDocumentTitle('Platform withdrawals')
  return (
    <>
      <PageHeader title="Platform withdrawals" subtitle="Money your subscriptions collected into the platform's own Monime account. Restaurants' payments are never in this account." />
      <WithdrawalsPanel base="/payments/platform/withdrawals/" />
    </>
  )
}
