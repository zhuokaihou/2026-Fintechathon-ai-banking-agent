import BillChangeReview from './BillAnalysis/BillChangeReview';
import type { ComponentProps } from 'react';

export default function NovaBillCard(props: ComponentProps<typeof BillChangeReview>) {
  return <article className="card nova-transfer-card nova-bill-card" aria-label="账单修改确认卡">
    <BillChangeReview {...props} />
  </article>;
}
