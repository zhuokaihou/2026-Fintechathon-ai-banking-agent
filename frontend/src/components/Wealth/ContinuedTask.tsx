import { lazy, Suspense, useEffect, useState } from 'react';
import { getNovaWealthCards, type NovaWealthCard } from '../../services/nova';

const WealthTask = lazy(() => import('../NovaWealthCard'));

export default function ContinuedTask({ sessionId, taskId, userId, contextId, onActivity, onClose }: {
  sessionId: string;
  taskId: string;
  userId: string;
  contextId: string;
  onActivity: () => void;
  onClose: () => void;
}) {
  const [task, setTask] = useState<NovaWealthCard>();
  const [attempt, setAttempt] = useState(0);
  const [error, setError] = useState(false);

  useEffect(() => {
    let live = true;
    setError(false);
    getNovaWealthCards(sessionId).then(cards => {
      if (!live) return;
      const original = cards.find(card => card.task_id === taskId && card.context_id === contextId);
      if (original) setTask(original);
      else setError(true);
    }).catch(() => { if (live) setError(true); });
    return () => { live = false; };
  }, [sessionId, taskId, contextId, attempt]);

  return <section className="wealth-continued-task" aria-label="继续原理财任务">
    {error ? <p role="alert">暂时无法读取原任务。<button type="button" className="secondary" onClick={() => setAttempt(value => value + 1)}>重新读取</button></p>
      : task ? <Suspense fallback={<p role="status">正在恢复原任务…</p>}>
        <WealthTask inWorkspace card={task} userId={userId} disabled={false} onActivity={onActivity}
          onUpdated={cards => {
            const current = cards.find(card => card.task_id === taskId && card.context_id === contextId);
            if (current) setTask(current);
          }} />
      </Suspense> : <p role="status">正在读取原任务…</p>}
    <button type="button" className="secondary" onClick={onClose}>返回理财工作台</button>
  </section>;
}
