import { useState } from 'react';
import { auditNovaTurn, type AuditPage } from '../services/audit';
import { beijingTime } from '../utils/time';
import { actionLabel, evidenceSummary, outcomeLabel } from './Audit/view';

export default function NovaTurnAudit({ sessionId, requestId }: { sessionId: string; requestId: string }) {
  const [page, setPage] = useState<AuditPage>();
  const [status, setStatus] = useState<'idle' | 'loading' | 'missing' | 'failed'>('idle');

  async function load() {
    setStatus('loading');
    try {
      setPage(await auditNovaTurn(sessionId, requestId));
      setStatus('idle');
    } catch (error) {
      const response = (error as { response?: { status?: number } }).response;
      setStatus(response?.status === 404 ? 'missing' : 'failed');
    }
  }

  return <details className="nova-turn-audit" onToggle={event => {
    if (event.currentTarget.open && !page && status === 'idle') void load();
  }}>
    <summary>核对本轮处理记录</summary>
    {status === 'loading' && <p role="status">正在读取处理记录…</p>}
    {status === 'missing' && <p>这条回复没有可查看的处理记录。</p>}
    {status === 'failed' && <p role="alert">处理记录暂时无法加载。 <button type="button" onClick={() => void load()}>重试</button></p>}
    {page && <>
      <ol>{page.items.map(event => <li key={event.event_id}>
        <strong>{actionLabel(event)}</strong> <span>· {outcomeLabel(event)}</span>
        <small>{beijingTime(event.occurred_at)}</small>
        {evidenceSummary(event).map(note => <p key={note}>{note}</p>)}
      </li>)}</ol>
      {page.next_cursor && <p>此处显示最近 50 项。完整记录可在银行的操作记录中查询。</p>}
    </>}
  </details>;
}
