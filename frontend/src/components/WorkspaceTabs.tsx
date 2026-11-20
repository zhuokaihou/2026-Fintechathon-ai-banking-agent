import type { KeyboardEvent } from 'react';

export default function WorkspaceTabs<T extends string>({ id, label, items, value, onChange, className = '', panelId, isDisabled }: {
  id: string;
  className?: string;
  label: string;
  items: readonly (readonly [T, string])[];
  value: T;
  onChange: (value: T) => void;
  panelId?: (value: T) => string;
  isDisabled?: (value: T) => boolean;
}) {
  function move(event: KeyboardEvent<HTMLButtonElement>, current: T) {
    const offsets: Record<string, number> = { ArrowLeft: -1, ArrowRight: 1 };
    const offset = offsets[event.key];
    if (offset === undefined && event.key !== 'Home' && event.key !== 'End') return;
    event.preventDefault();
    const enabled = items.filter(([key]) => !isDisabled?.(key));
    const index = enabled.findIndex(([key]) => key === current);
    const next = event.key === 'Home' ? 0 : event.key === 'End' ? enabled.length - 1
      : (index + offset + enabled.length) % enabled.length;
    const tab = enabled[next][0];
    onChange(tab);
    document.getElementById(`${id}-tab-${tab}`)?.focus();
  }

  return <div className={'workspace-tabs ' + className} role="tablist" aria-label={label}>
    {items.map(([key, title]) => <button type="button" role="tab" key={key}
      id={`${id}-tab-${key}`} aria-controls={panelId?.(key) ?? `${id}-panel-${key}`} disabled={isDisabled?.(key)}
      aria-selected={key === value} tabIndex={key === value ? 0 : -1}
      onClick={() => onChange(key)} onKeyDown={event => move(event, key)}>{title}</button>)}
  </div>;
}
