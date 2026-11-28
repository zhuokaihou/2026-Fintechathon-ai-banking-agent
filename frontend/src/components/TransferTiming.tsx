import { useRef } from 'react';
import { beijingInput } from '../utils/time';
import './transferTiming.css';

type TransferMode = 'instant' | 'scheduled';

interface Props {
  mode: TransferMode;
  onModeChange: (mode: TransferMode) => void;
  scheduledAt: string;
  onScheduledAtChange: (value: string) => void;
  scheduleId?: string;
  scheduleHint?: string;
  schedulePlaceholder?: string;
  disabled?: boolean;
  required?: boolean;
}

export default function TransferTiming({ mode, onModeChange, scheduledAt, onScheduledAtChange,
  scheduleId, scheduleHint, schedulePlaceholder, disabled, required }: Props) {
  const inputRef = useRef<HTMLInputElement>(null);
  const timeInput = <input ref={inputRef} id={scheduleId} type="datetime-local" aria-label="执行时间（北京时间）"
    min={beijingInput(new Date())} value={scheduledAt} required={required} disabled={disabled}
    aria-invalid={schedulePlaceholder && required && !scheduledAt ? true : undefined}
    onChange={event => onScheduledAtChange(event.target.value)} />;

  function openCalendar() {
    const input = inputRef.current;
    if (!input || input.disabled) return;
    input.focus();
    if (typeof input.showPicker === 'function') {
      try {
        input.showPicker();
        return;
      } catch {
        // Embedded browsers can restrict showPicker. Keep the native field editable.
      }
    }
    input.click();
  }
  return <div className="transfer-timing">
    <div className="transfer-field-head">
      <span>执行时间</span>
      <div className="transfer-segmented" role="group" aria-label="执行时间">
        <button type="button" aria-pressed={mode === 'instant'} disabled={disabled} onClick={() => onModeChange('instant')}>立即</button>
        <button type="button" aria-pressed={mode === 'scheduled'} disabled={disabled} onClick={() => onModeChange('scheduled')}>定时</button>
      </div>
    </div>
    {mode === 'scheduled' && <div className="transfer-schedule">
      {schedulePlaceholder ? <div className="transfer-schedule-field">
        {timeInput}
        {!scheduledAt && <span className="transfer-schedule-placeholder" aria-hidden="true">{schedulePlaceholder}</span>}
        {required && !scheduledAt && <span className="nova-missing-mark" aria-hidden="true">*</span>}
        <button type="button" className="transfer-schedule-calendar" aria-label="选择转账日期和时间"
          disabled={disabled} onClick={openCalendar}>
          <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor"
            strokeWidth="1.7" strokeLinecap="round" aria-hidden="true">
            <rect x="3.5" y="5.5" width="17" height="15" rx="2.5" />
            <path d="M7.5 3v5m9-5v5m-12.5 3.5h16" />
          </svg>
        </button>
      </div> : timeInput}
      {scheduleHint && <small>{scheduleHint}</small>}
    </div>}
  </div>;
}
