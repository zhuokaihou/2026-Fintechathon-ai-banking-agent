import { useEffect, useId, useState } from 'react';
import './helpTooltip.css';

export default function HelpTooltip({ label, text, placement = 'above' }: {
  label: string; text: string; placement?: 'above' | 'side';
}) {
  const id = useId();
  const [open, setOpen] = useState(false);

  useEffect(() => {
    if (!open) return;
    const dismiss = (event: KeyboardEvent) => {
      if (event.key === 'Escape' && !event.defaultPrevented) {
        event.preventDefault();
        setOpen(false);
      }
    };
    document.addEventListener('keydown', dismiss);
    return () => document.removeEventListener('keydown', dismiss);
  }, [open]);

  return <span className={`help-tooltip help-tooltip-${placement}`}
    onMouseEnter={() => setOpen(true)}
    onMouseLeave={event => { if (!event.currentTarget.querySelector(':focus-visible')) setOpen(false); }}>
    <button type="button" className="secondary help-tooltip-trigger" aria-label={label} aria-describedby={id}
      onFocus={event => { if (event.currentTarget.matches(':focus-visible')) setOpen(true); }}
      onBlur={event => { if (!event.currentTarget.parentElement?.matches(':hover')) setOpen(false); }}>
      <span aria-hidden="true">i</span>
    </button>
    <span id={id} role="tooltip" className="help-tooltip-content" hidden={!open}>{text}</span>
  </span>;
}
