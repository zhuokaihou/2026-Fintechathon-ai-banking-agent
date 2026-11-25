import { useEffect, useRef, useState, type ReactNode } from 'react';

export default function NovaComposerFeedback({ children }: { children: ReactNode }) {
  const visible = Boolean(children);
  const latest = useRef<ReactNode>(null);
  const [cleared, setCleared] = useState(true);
  if (visible) latest.current = children;
  useEffect(() => {
    if (visible) {
      setCleared(false);
      return;
    }
    const reduced = matchMedia('(prefers-reduced-motion: reduce)').matches;
    const id = window.setTimeout(() => {
      latest.current = null;
      setCleared(true);
    }, reduced ? 0 : 320);
    return () => window.clearTimeout(id);
  }, [visible]);

  return <div className="nova-composer-feedback" data-visible={visible} aria-hidden={!visible}>
    <div className="nova-composer-feedback-clip">
      <div className="nova-composer-feedback-content">{visible || !cleared ? latest.current : null}</div>
    </div>
  </div>;
}
