import type { Preview } from '../../services/wealth';
import { ConfirmationFields } from '../ConfirmationSummary';

export default function TradeDisclosure({ preview }: { preview: Preview }) {
  const { disclosure } = preview;
  const instant = preview.execution_policy === 'competition-instant-v1';
  const terms = [
    ['管理机构', disclosure.manager],
    ['最低持有期', disclosure.holding_period_days == null ? null : `${disclosure.holding_period_days} 天`],
    ['计价', instant ? '按最新已公布的有效净值计价。' : disclosure.pricing],
    ['费用', instant ? null : disclosure.fees],
    ['到账', instant ? '成交后即时入账。' : disclosure.settlement || disclosure.liquidity],
    ['撤销', instant ? '成交后不可撤回。' : disclosure.cancellation],
  ];
  return <>
    <p className="confirmation-meta">{preview.product_risk_level ? `风险等级 R${preview.product_risk_level} · ` : ''}投资可能损失本金。</p>
    <details className="confirmation-details">
      <summary>产品披露</summary>
      <ConfirmationFields fields={terms.flatMap(([label, value]) => label && value ? [{ label, value, wide: true }] : [])} />
    </details>
  </>;
}
