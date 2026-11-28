import type { ReactNode } from 'react';

type Props = {
  children: ReactNode;
  dismissLabel: string;
  onDismiss: () => void;
};

export default function GlobalNotice({ children, dismissLabel, onDismiss }: Props) {
  return <div className="notice global-notice">
    <div className="global-notice-message" role="status">{children}</div>
    <button type="button" className="global-notice-dismiss" aria-label={dismissLabel} onClick={onDismiss}>×</button>
  </div>;
}
