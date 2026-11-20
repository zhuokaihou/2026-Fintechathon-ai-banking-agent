import { cloneElement, isValidElement, useEffect, useRef, type HTMLAttributes, type ReactNode } from 'react';
import { createPortal } from 'react-dom';
import './modal.css';

let openModals = 0;
let originalOverflow = '';

interface ModalProps extends HTMLAttributes<HTMLDivElement> {
  scope?: string;
  inline?: boolean;
  onDismiss?: () => void;
  dismissDisabled?: boolean;
  dismissLabel?: string;
}

/** All blocking dialogs live outside page stacking contexts; inline task steps stay inline. */
export default function Modal({ children, className = '', scope = '', inline = false, onDismiss,
  dismissDisabled = false, dismissLabel = '关闭', ...props }: ModalProps) {
  const overlay = useRef<HTMLDivElement>(null);
  const dismissAction = useRef<HTMLButtonElement>(null);
  useEffect(() => {
    if (inline) return;
    const previous = document.activeElement as HTMLElement | null;
    if (openModals++ === 0) {
      originalOverflow = document.body.style.overflow;
      document.body.style.overflow = 'hidden';
    }
    const controls = () => Array.from(overlay.current?.querySelectorAll<HTMLElement>(
      'button:not(:disabled),input:not(:disabled),select:not(:disabled),textarea:not(:disabled),a[href],[tabindex="0"]') ?? [])
      .filter(element => element.getClientRects().length > 0);
    if (!overlay.current?.contains(document.activeElement)) {
      const items = controls();
      (items.find(item => item !== dismissAction.current) ?? items[0] ?? overlay.current)?.focus();
    }
    const isTopmost = () => {
      const layers = document.querySelectorAll('.app-modal-backdrop');
      return layers[layers.length - 1] === overlay.current;
    };
    const escape = (event: KeyboardEvent) => {
      if (event.key === 'Escape' && !event.defaultPrevented && isTopmost() &&
          dismissAction.current && !dismissAction.current.disabled) {
        event.preventDefault();
        dismissAction.current.click();
      }
    };
    const trap = (event: KeyboardEvent) => {
      if (event.key !== 'Tab' || event.defaultPrevented || !isTopmost()) return;
      const items = controls();
      const index = items.indexOf(document.activeElement as HTMLElement);
      if (!items.length) { event.preventDefault(); overlay.current?.focus(); }
      else if (event.shiftKey && index <= 0) { event.preventDefault(); items[items.length - 1].focus(); }
      else if (!event.shiftKey && (index < 0 || index === items.length - 1)) { event.preventDefault(); items[0].focus(); }
    };
    document.addEventListener('keydown', trap);
    window.addEventListener('keydown', escape);
    return () => {
      document.removeEventListener('keydown', trap);
      window.removeEventListener('keydown', escape);
      if (--openModals === 0) document.body.style.overflow = originalOverflow;
      if (previous?.isConnected) previous.focus();
    };
  }, [inline]);
  if (inline) return <div {...props} className={className}>{children}</div>;
  const surface = onDismiss && isValidElement<{children?: ReactNode}>(children)
    ? cloneElement(children, {}, <>
      <button ref={dismissAction} type="button" className="secondary app-dialog-close" aria-label={dismissLabel}
        disabled={dismissDisabled} onClick={event => { event.stopPropagation(); onDismiss(); }}>×</button>
      {children.props.children}
    </>)
    : children;
  return createPortal(<div className="modal-root home-workspace"><div className={`modal-context ${scope}`}>
    <div {...props} ref={overlay} tabIndex={-1} className={`app-modal-backdrop ${className}`}>{surface}</div>
  </div></div>, document.body);
}
