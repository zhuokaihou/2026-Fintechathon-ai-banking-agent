import type { Subscription } from '../services/bank';
import { formatFen } from '../utils/money';
import { beijingTime } from '../utils/time';
import { ConfirmationFields, ConfirmationHeading } from './ConfirmationSummary';

const billingPeriods: Record<string, string> = { MONTHLY: '每月', YEARLY: '每年', WEEKLY: '每周' };

export default function SubscriptionCancellationConfirmation({ subscription, expiresAt }: {
  subscription: Subscription;
  expiresAt?: string;
}) {
  const { merchant_name, amount_fen, currency, billing_cycle, debit_account_label, next_charge_at } = subscription;
  const amount = currency === 'CNY' ? formatFen(amount_fen) : `${(amount_fen / 100).toFixed(2)} ${currency}`;
  return <section className="confirmation-summary confirmation-panel" aria-label="取消订阅核对">
    <ConfirmationHeading title={merchant_name} label="取消订阅" amount={amount} amountLabel={billingPeriods[billing_cycle] ?? '周期金额'} />
    <ConfirmationFields fields={[
      { label: '扣费账户', value: debit_account_label },
      { label: '原计划扣费（北京时间）', value: beijingTime(next_charge_at) },
      ...(expiresAt ? [{ label: '确认有效至（北京时间）', value: beijingTime(expiresAt) }] : []),
    ]} />
    <p className="confirmation-meta">取消后将停止自动扣费。</p>
  </section>;
}
