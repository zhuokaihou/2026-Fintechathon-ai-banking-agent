import type { NovaWealthCard } from '../../services/nova';
import type { ManualPrefill } from '../../services/manualPrefill';

export function continuationTarget(handoff?: ManualPrefill) {
  const task = handoff?.task as Partial<NovaWealthCard> | undefined;
  if (!task?.task_id || !handoff?.sessionId || task.nova_session_id !== handoff.sessionId || task.execution_plan_id) return;
  switch (task.command?.kind) {
    case 'planning': return 'planning';
    case 'recommend': case 'purchase': return 'target';
    case 'positions': case 'redeem': return 'holdings';
  }
}
