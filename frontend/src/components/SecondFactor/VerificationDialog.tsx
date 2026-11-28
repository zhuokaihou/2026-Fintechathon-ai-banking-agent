import { useRef, useState, type ComponentProps, type ReactNode } from 'react';
import Modal from '../Modal';
import { SecondFactor } from './index';
import './verificationDialog.css';

type Props = Omit<ComponentProps<typeof SecondFactor>, 'onChange'> & {
  onFactor: ComponentProps<typeof SecondFactor>['onChange'];
  code: string;
  onCode: (code: string) => void;
  onSubmit: () => void | Promise<void>;
  submitLabel?: string;
  error?: string;
  summary?: ReactNode;
};

export default function VerificationDialog({
  purpose, referenceId, factor, onFactor, disabled, code, onCode, onSubmit,
  error, summary, submitLabel = '提交验证', onDismiss,
}: Props & { onDismiss: () => void }) {
  const canSubmit = !disabled && !!factor && code.length === 6;
  return <Modal className="identity-verification-modal" scope={`verification-${purpose}`} onDismiss={onDismiss} dismissDisabled={disabled}
    dismissLabel="关闭身份验证">
    <section className="card identity-verification-dialog" role="dialog" aria-modal="true" aria-label="身份验证">
      {summary}
      <h2>身份验证</h2>
      <form onSubmit={event => { event.preventDefault(); if (canSubmit) void onSubmit(); }}>
        <SecondFactor purpose={purpose} referenceId={referenceId} factor={factor} onChange={onFactor} onCode={onCode} disabled={disabled} />
        <label>6 位验证码<input inputMode="numeric" autoComplete="one-time-code" maxLength={6}
          value={code} disabled={disabled} onChange={event => onCode(event.target.value.replace(/\D/g, '').slice(0, 6))} /></label>
        {error && <p className="error" role="alert">{error}</p>}
        <div className="confirmation-actions">
          <button type="button" className="secondary" disabled={disabled} onClick={onDismiss}>返回</button>
          <button type="submit" disabled={!canSubmit}>{disabled ? '验证中…' : submitLabel}</button>
        </div>
      </form>
    </section>
  </Modal>;
}

/** Closing the dialog leaves the existing bank authorization available to resume. */
export function WorkbenchVerification(props: Props) {
  const [open, setOpen] = useState(true);
  const trigger = useRef<HTMLButtonElement>(null);
  const dismiss = () => {
    props.onCode('');
    setOpen(false);
    requestAnimationFrame(() => trigger.current?.focus({ preventScroll: true }));
  };
  return <>
    <button ref={trigger} type="button" disabled={open || props.disabled} onClick={() => setOpen(true)}>继续身份验证</button>
    {open && <VerificationDialog {...props} onDismiss={dismiss} />}
  </>;
}
