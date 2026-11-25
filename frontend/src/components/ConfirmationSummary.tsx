import type { ReactNode } from 'react';
import './confirmationSummary.css';

export type ConfirmationField = {
  key?: string;
  label: string;
  value: ReactNode;
  wide?: boolean;
};

export function ConfirmationHeading({ title, label, amount, amountLabel }: {
  title: ReactNode;
  label?: string;
  amount?: ReactNode;
  amountLabel?: string;
}) {
  return <div className="confirmation-heading">
    <div className="confirmation-identity">
      <strong>{title}</strong>
      {label && <span>{label}</span>}
    </div>
    {amount != null && <div className="confirmation-amount">
      <strong>{amount}</strong>
      {amountLabel && <span>{amountLabel}</span>}
    </div>}
  </div>;
}

export function ConfirmationFields({ fields }: { fields: ConfirmationField[] }) {
  return <dl className="confirmation-fields">{fields.map(({ key, label, value, wide }) =>
    <div key={key ?? label} className={wide ? 'confirmation-field-wide' : undefined}>
      <dt>{label}</dt>
      <dd>{value}</dd>
    </div>
  )}</dl>;
}
