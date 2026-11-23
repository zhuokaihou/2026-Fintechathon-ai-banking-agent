import { useEffect, useRef, useState } from 'react';
import { trackCardSave } from './NovaTaskPresentation';
import { requestFeedback } from '../utils/requestFeedback';

/** 任务卡字段“改完即写回”。
 *  - 下拉框、勾选、日期时间这类一次选定的控件在变化时调用 autosave(覆盖值)；
 *  - 文本、金额输入框在离开输入框（onBlur）或回车时调用 autosave()。
 *  保存请求串行执行，每次都与卡上最新保存的内容比对，只提交本人改动的字段；
 *  卡片版本变化（本人或 NOVA 修改）时，本人没有动过的字段回到卡上的最新值，正在编辑的字段保留输入。 */
export function useCardAutosave<V extends Record<string, unknown>, C>({ resetKey, version, initial, values, setters,
  build, save, enabled, unsaved }: {
  resetKey: string;
  version: number | undefined;
  initial: V;
  values: V;
  setters: { [K in keyof V]: (value: V[K]) => void };
  /** 返回要写回的改动；null 表示没有改动；字符串表示输入不合法（只提示，不保存）。 */
  build: (next: V, saved: V) => C | string | null;
  /** 写回卡片，返回写回后的卡片版本。 */
  save: (changes: C, version: number) => Promise<number | undefined>;
  enabled: boolean;
  /** build 有意跳过、本次没有写回的字段（如尚未输完整的号码）。 */
  unsaved?: (next: V, saved: V) => (keyof V)[];
}) {
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState('');
  const latest = useRef({ version, initial, values });
  latest.current = { version, initial, values };
  const shown = useRef(initial);
  const chain = useRef<Promise<unknown>>(Promise.resolve());

  useEffect(() => {
    const before = shown.current, current = latest.current.values;
    for (const key of Object.keys(initial) as (keyof V)[]) {
      if (JSON.stringify(current[key]) === JSON.stringify(before[key])) setters[key](initial[key]);
    }
    shown.current = initial;
  }, [resetKey, version]);

  /** 把与卡上不同的字段写回卡片，返回写回后的版本。 */
  function persist(override: Partial<V> = {}): Promise<number | undefined> {
    const step = chain.current.catch(() => {}).then(async () => {
      const { version: current, initial: saved, values: now } = latest.current;
      if (current === undefined) return current;
      const next = { ...now, ...override } as V;
      const changes = build(next, saved);
      if (changes === null) return current;
      if (typeof changes === 'string') throw new Error(changes);
      const updated = await save(changes, current);
      const written = { ...next };
      for (const key of unsaved?.(next, saved) ?? []) written[key] = saved[key];
      // 下一次保存可能在 React 重新渲染前开始，先把刚写回的内容当作比对基准；
      // 刚写回的字段在卡片刷新后显示服务端规范化后的值（如号码尾号）。
      latest.current = { ...latest.current, version: updated ?? current, initial: written };
      shown.current = { ...shown.current, ...Object.fromEntries((Object.keys(written) as (keyof V)[])
        .filter(key => JSON.stringify(written[key]) !== JSON.stringify(saved[key])).map(key => [key, next[key]])) };
      return updated ?? current;
    });
    chain.current = step;
    return trackCardSave(step);
  }

  function autosave(override: Partial<V> = {}) {
    if (!enabled) return;
    setSaving(true); setError('');
    void persist(override).catch(cause => setError(requestFeedback(cause))).finally(() => setSaving(false));
  }

  return { persist, autosave, saving, error, setError };
}
