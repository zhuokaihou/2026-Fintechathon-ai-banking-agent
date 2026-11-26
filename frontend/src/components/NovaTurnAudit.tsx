import { useState } from 'react';
import { auditNovaTurn, type AuditPage } from '../services/audit';
import { beijingTime } from '../utils/time';
import { actionLabel, evidenceSummary, outcomeLabel } from './Audit/view';

export default function NovaTurnAudit({ sessionId, requestId }: { sessionId: string; requestId: string }) {
  const [page, setPage] = useState<AuditPage>();
  const [status, setStatus] = useState<'idle' | 'loading' | 'missing' | 'failed'>('idle');

  async function load(cursor?: string) {
    if (status === 'loading') return;
    setStatus('loading');
    try {
      const next = await auditNovaTurn(sessionId, requestId, cursor);
      setPage(previous => cursor && previous ? { ...next, items: [...next.items, ...previous.items] } : next);
      setStatus('idle');
    } catch (error) {
      const response = (error as { response?: { status?: number } }).response;
      setStatus(!cursor && response?.status === 404 ? 'missing' : 'failed');
    }
  }

  return <details className="nova-turn-audit" onToggle={event => {
    if (event.currentTarget.open && !page && status === 'idle') void load();
  }}>
    <summary>核对本轮处理记录</summary>
    {status === 'loading' && <p role="status">正在读取处理记录…</p>}
    {status === 'missing' && <p>这条回复没有可查看的处理记录。</p>}
    {status === 'failed' && <p role="alert">处理记录暂时无法加载。 <button type="button" onClick={() => void load(page?.next_cursor ?? undefined)}>重试</button></p>}
    {page && <>
      {(page.next_cursor || page.items.length > 50) && <button className="text-button" type="button"
        aria-disabled={!page.next_cursor || status !== 'idle'}
        onClick={() => { if (page.next_cursor && status === 'idle') void load(page.next_cursor); }}>
        {page.next_cursor ? '加载更早的处理记录' : '本轮记录已全部显示'}
      </button>}
      <ol>{page.items.map(event => <li key={event.event_id}>
        <strong>{actionLabel(event)}</strong> <span>· {outcomeLabel(event)}</span>
        <small>{beijingTime(event.occurred_at)}</small>
        {evidenceSummary(event).map(note => <p key={note}>{note}</p>)}
      </li>)}</ol>
    </>}
  </details>;
}
