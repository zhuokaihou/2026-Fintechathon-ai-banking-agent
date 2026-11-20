import { useId, useLayoutEffect, useRef, useState, type ReactNode } from 'react';
import { createPortal } from 'react-dom';
import './explanationPopover.css';

export default function ExplanationPopover({ label, children, wide = false }: { label: string; children: ReactNode; wide?: boolean }) {
  const id = useId();
  const [open, setOpen] = useState(false);
  const trigger = useRef<HTMLButtonElement>(null);
  const panel = useRef<HTMLDivElement>(null);
  const closeButton = useRef<HTMLButtonElement>(null);
  const portalRoot = trigger.current?.closest('.app-modal-backdrop [aria-modal="true"]') ?? document.getElementById('root');

  function dismiss() {
    setOpen(false);
    trigger.current?.focus({ preventScroll: true });
  }

  useLayoutEffect(() => {
    const anchor = trigger.current;
    const popup = panel.current;
    if (!open || !anchor || !popup) return;

    const position = () => {
      const bounds = anchor.getBoundingClientRect();
      const viewport = document.documentElement;
      if (bounds.bottom <= 0 || bounds.top >= viewport.clientHeight || !anchor.getClientRects().length) {
        setOpen(false);
        return;
      }
      const margin = 12;
      const gap = 6;
      const below = viewport.clientHeight - bounds.bottom - margin - gap;
      const above = bounds.top - margin - gap;
      popup.style.maxHeight = '';
      const showBelow = below >= popup.offsetHeight || below >= above;
      popup.style.maxHeight = `${Math.max(0, showBelow ? below : above)}px`;
      popup.style.left = `${Math.max(margin, Math.min(bounds.left, viewport.clientWidth - popup.offsetWidth - margin))}px`;
      popup.style.top = `${showBelow ? bounds.bottom + gap : bounds.top - gap - popup.offsetHeight}px`;
    };

    const outside = (event: PointerEvent) => {
      const target = event.target;
      if (target instanceof Node && !anchor.contains(target) && !popup.contains(target)) {
        setOpen(false);
      }
    };

    function onKeyDown(event: KeyboardEvent) {
      if (event.key !== 'Escape' || event.defaultPrevented) return;
      event.preventDefault();
      dismiss();
    }

    position();
    closeButton.current?.focus({ preventScroll: true });
    const observer = new ResizeObserver(position);
    observer.observe(anchor);
    window.addEventListener('resize', position);
    window.addEventListener('scroll', position, true);
    document.addEventListener('pointerdown', outside);
    document.addEventListener('keydown', onKeyDown);
    return () => {
      observer.disconnect();
      window.removeEventListener('resize', position);
      window.removeEventListener('scroll', position, true);
      document.removeEventListener('pointerdown', outside);
      document.removeEventListener('keydown', onKeyDown);
    };
  }, [open]);

  return <>
    <button type="button" className="explanation-trigger" ref={trigger}
      aria-haspopup="dialog" aria-expanded={open} aria-controls={open ? id : undefined}
      onClick={() => setOpen(value => !value)}>
      <span className="explanation-icon" aria-hidden="true">i</span>{label}
    </button>
    {open && portalRoot && createPortal(
      <div id={id} ref={panel} className={wide ? 'explanation-popover explanation-wide' : 'explanation-popover'} role="dialog" aria-labelledby={id + '-title'}>
        <div className="explanation-heading">
          <h3 id={id + '-title'}>{label}</h3>
          <button type="button" ref={closeButton} className="explanation-close" aria-label="关闭说明" onClick={dismiss}>×</button>
        </div>
        <div className="explanation-content">{children}</div>
      </div>,
      portalRoot,
    )}
  </>;
}
