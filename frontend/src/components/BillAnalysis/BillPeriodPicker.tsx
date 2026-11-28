import { useEffect, useId, useRef, useState } from 'react';

type Props = {
  period?: 'month' | 'year';
  label?: string;
  value: string;
  latestMonth: string;
  onChange: (date: string) => void;
};

export default function BillPeriodPicker({ period = 'month', label = '月份', value, latestMonth, onChange }: Props) {
  const id = useId();
  const root = useRef<HTMLDivElement>(null);
  const trigger = useRef<HTMLButtonElement>(null);
  const [browsingYear, setBrowsingYear] = useState<string | null>(null);
  const open = browsingYear !== null;
  const latestYear = Number(latestMonth.slice(0, 4));
  const years = Array.from({ length: latestYear - 2000 + 1 }, (_, i) => {
    const year = latestYear - i;
    return <option key={year} value={year}>{year}年</option>;
  });

  useEffect(() => {
    if (!open) return;
    const dismiss = (event: PointerEvent) => {
      if (!root.current?.contains(event.target as Node)) setBrowsingYear(null);
    };
    document.addEventListener('pointerdown', dismiss);
    return () => document.removeEventListener('pointerdown', dismiss);
  }, [open]);

  if (period === 'year') {
    return <label>年份<select value={value} onChange={e => onChange(e.target.value)}>{years}</select></label>;
  }

  function close() {
    setBrowsingYear(null);
    trigger.current?.focus();
  }

  return <div className="bill-month-picker" ref={root}
    onBlur={e => { if (!e.currentTarget.contains(e.relatedTarget)) setBrowsingYear(null); }}
    onKeyDown={e => { if (open && e.key === 'Escape') { e.preventDefault(); close(); } }}>
    <label htmlFor={id}>{label}</label>
    <button type="button" className="secondary bill-month-trigger" id={id} ref={trigger}
      aria-label={`${label}，${value}`} aria-expanded={open} aria-controls={open ? id + '-panel' : undefined}
      onClick={() => setBrowsingYear(open ? null : value.slice(0, 4))}>
      {value.replace('-', '年')}月
      <svg aria-hidden="true" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round">
        <rect x="3" y="5" width="18" height="16" rx="3"/><path d="M7 3v4m10-4v4M3 11h18"/>
      </svg>
    </button>
    {open && <div id={id + '-panel'} className="bill-month-panel" role="group" aria-label={`选择${label}`}>
      <select aria-label="年份" value={browsingYear} onChange={e => setBrowsingYear(e.target.value)}>{years}</select>
      <div className="bill-month-grid">
        {Array.from({ length: 12 }, (_, i) => {
          const month = i + 1;
          const date = `${browsingYear}-${String(month).padStart(2, '0')}`;
          return <button key={month} type="button" className="secondary" disabled={date > latestMonth}
            aria-pressed={date === value} onClick={() => { onChange(date); close(); }}>{month}月</button>;
        })}
      </div>
    </div>}
  </div>;
}
