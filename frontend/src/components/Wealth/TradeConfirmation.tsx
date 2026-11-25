import { money, type Preview } from '../../services/wealth';
import { beijingTime } from '../../utils/time';
import { ConfirmationFields, ConfirmationHeading, type ConfirmationField } from '../ConfirmationSummary';
import TradeDisclosure from './TradeDisclosure';

export default function TradeConfirmation({ preview, redemption }: {
  preview: Preview;
  redemption?: { holding_ratio: string; estimated_market_value_fen: number };
}) {
  const { command, estimate } = preview;
  const purchase = command.direction === 'purchase';
  const dates: ConfirmationField[] = preview.pricing_date &&
      preview.pricing_date === preview.confirm_date && preview.confirm_date === preview.cash_date
    ? [{ label: '计价、确认与到账日', value: preview.cash_date }]
    : [
        { label: '计价日', value: preview.pricing_date || '—' },
        { label: '确认日', value: preview.confirm_date || '—' },
        { label: '预计到账日', value: preview.cash_date || '—' },
      ];
  const quick = command.redemption_mode === 'quick';
  return <article className="confirmation-summary">
    <ConfirmationHeading title={preview.product_name} amount={purchase ? money(command.amount_fen) : `${command.units} 份`}
      amountLabel={purchase ? '申购金额' : '赎回份额'} />
    <ConfirmationFields fields={[
      purchase ? { label: '估算份额', value: estimate?.units ?? '—' } : { label: '预计到账', value: money(estimate?.cash_fen) },
      { label: '估算费用', value: money(estimate?.fee_fen) },
      ...(preview.estimated_nav != null ? [{ label: '估算净值', value: preview.estimated_nav }] : []),
      { label: '净值日期', value: preview.estimated_nav_date || '—' },
      ...(redemption ? [
        { label: '拟赎回市值', value: money(redemption.estimated_market_value_fen) },
        { label: '占持仓比例', value: `${(Number(redemption.holding_ratio) * 100).toFixed(4)}%` },
      ] : []),
    ]} />
    <ConfirmationFields fields={[
      ...dates,
      { label: '预览有效至（北京时间）', value: beijingTime(preview.expires_at) },
    ]} />
    {quick && <details className="confirmation-details">
      <summary>快赎报价与限额</summary>
      <ConfirmationFields fields={[
        { label: '本次绑定到账', value: money(command.quoted_cash_fen) },
        { label: '净值可用时间', value: estimate?.nav_available_at ? beijingTime(estimate.nav_available_at) : '需重新预览' },
        { label: '本自然日已支付', value: money(estimate?.daily_used_fen) },
        { label: '受理前剩余额度', value: money(estimate?.daily_remaining_fen) },
        { label: '快赎时段（北京时间）', value: estimate?.contract
          ? `${estimate.contract.start}—${estimate.contract.end}（不含结束时刻） · ${estimate.contract.window === 'trading_day' ? '仅模拟交易日' : '自然日，维护窗口除外'}`
          : '待核验', wide: true },
      ]} />
      <p className="confirmation-meta">同轮次所有账户共享快赎额度。</p>
    </details>}
    <TradeDisclosure preview={preview} />
  </article>;
}
