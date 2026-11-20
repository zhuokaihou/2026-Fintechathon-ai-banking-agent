import { beijingInput } from '../utils/time';
import './transferTiming.css';

type TransferMode = 'instant' | 'scheduled';

interface Props {
  mode: TransferMode;
  onModeChange: (mode: TransferMode) => void;
  scheduledAt: string;
  onScheduledAtChange: (value: string) => void;
  scheduleId?: string;
  scheduleHint: string;
  disabled?: boolean;
  required?: boolean;
}

export default function TransferTiming({ mode, onModeChange, scheduledAt, onScheduledAtChange,
  scheduleId, scheduleHint, disabled, required }: Props) {
  return <div className="transfer-timing">
    <div className="transfer-field-head">
      <span>执行时间</span>
      <div className="transfer-segmented" role="group" aria-label="执行时间">
        <button type="button" aria-pressed={mode === 'instant'} disabled={disabled} onClick={() => onModeChange('instant')}>立即</button>
        <button type="button" aria-pressed={mode === 'scheduled'} disabled={disabled} onClick={() => onModeChange('scheduled')}>定时</button>
      </div>
    </div>
    {mode === 'scheduled' && <div className="transfer-schedule">
      <input id={scheduleId} type="datetime-local" aria-label="执行时间（北京时间）" min={beijingInput(new Date())}
        value={scheduledAt} required={required} disabled={disabled}
        onChange={event => onScheduledAtChange(event.target.value)} />
      <small>{scheduleHint}</small>
    </div>}
  </div>;
}
