import { useId } from 'react';
import './inlineRadioGroup.css';

export interface RadioOption<Value extends string> {
  value: Value;
  label: string;
}

interface Props<Value extends string> {
  label: string;
  options: readonly RadioOption<Value>[];
  value: Value;
  onChange: (value: Value) => void;
  disabled?: boolean;
}

export default function InlineRadioGroup<Value extends string>({ label, options, value, onChange, disabled }: Props<Value>) {
  const name = useId();
  return <fieldset className="inline-radio-group" disabled={disabled}>
    <legend>{label}</legend>
    <div className="inline-radio-options">
      {options.map(option => <label className="inline-radio-option" key={option.value}>
        <input type="radio" name={name} value={option.value} checked={value === option.value}
          onChange={() => onChange(option.value)} />
        <span>{option.label}</span>
      </label>)}
    </div>
  </fieldset>;
}
