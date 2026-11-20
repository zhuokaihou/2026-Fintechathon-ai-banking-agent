import { useEffect, useState, type FormEvent } from 'react';
import Modal from './Modal';
import { beijingTime } from '../utils/time';

type Feed = { saved: number; current: number; last_observed?: string | null };
type Status = {
  finals_mode: boolean;
  running: boolean;
  required_nav_date: string;
  total: number;
  feeds: Record<'market_history' | 'market_quote' | 'market_sharpe', Feed>;
  returns_coverage?: {
    ready: boolean;
    fund_count: number;
    date_count: number;
    examples: { code: string; date: string }[];
  };
  upstream_requests: number;
  last_error: string | null;
};

async function requestStatus(key: string, mode?: boolean, signal?: AbortSignal): Promise<Status> {
  const response = await fetch('/api/v1/wealth/market-maintenance', {
    method: mode === undefined ? 'GET' : 'PUT',
    headers: { 'X-Market-Maintenance-Key': key, 'Content-Type': 'application/json' },
    body: mode === undefined ? undefined : JSON.stringify({ finals_mode: mode }),
    cache: 'no-store',
    signal,
  });
  const data = await response.json();
  if (!response.ok) throw new Error(data.detail?.message ?? '无法读取行情维护状态。');
  return data;
}

export default function MarketMaintenance({ onClose }: { onClose: () => void }) {
  const [entry, setEntry] = useState('');
  const [key, setKey] = useState('');
  const [status, setStatus] = useState<Status | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const coverage = status?.returns_coverage;
  const waitingForCoverage = coverage?.ready === false && !status?.finals_mode;

  useEffect(() => {
    if (!key || busy) return;
    const controller = new AbortController();
    const timer = setInterval(() => {
      void requestStatus(key, undefined, controller.signal).then(next => {
        if (!controller.signal.aborted) setStatus(next);
      }).catch(() => {
        if (!controller.signal.aborted) setError('状态刷新失败，请关闭后重试。');
      });
    }, 5000);
    return () => { controller.abort(); clearInterval(timer); };
  }, [key, busy]);

  async function submit(event: FormEvent) {
    event.preventDefault();
    if (busy || !(status ? key : entry)) return;
    setBusy(true);
    setError('');
    try {
      if (status) {
        setStatus(await requestStatus(key, !status.finals_mode));
      } else {
        setStatus(await requestStatus(entry));
        setKey(entry);
        setEntry('');
      }
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : '行情维护请求失败，请重试。');
    } finally {
      setBusy(false);
    }
  }

  return <Modal className="login-market-overlay" onDismiss={onClose} dismissDisabled={busy} dismissLabel="关闭行情维护">
    <section className="login-market-window" role="dialog" aria-modal="true" aria-labelledby="market-title">
      <div className="login-market-head">
        <h2 id="market-title">行情维护</h2>
      </div>
      <form onSubmit={event => void submit(event)}>
        {!status ? <div className="login-field">
          <label htmlFor="market-key">维护口令</label>
          <div className="login-input-wrap">
            <input id="market-key" type="password" autoComplete="off" value={entry} required maxLength={256}
              disabled={busy} onChange={event => setEntry(event.target.value)} />
          </div>
        </div> : <>
          <p role="status">{busy ? '正在切换模式…' : status.finals_mode
            ? '决赛模式 · 行情补采已暂停' : status.running ? '普通模式 · 正在后台补采' : '普通模式 · 等待下一次检查'}</p>
          <dl className="login-market-stats">
            <div><dt>走势图已预热</dt><dd>{status.feeds.market_history.saved} / {status.total}</dd></div>
            <div><dt>净值达到 {status.required_nav_date}</dt><dd>{status.feeds.market_quote.current} / {status.total}</dd></div>
            <div><dt>夏普已保存</dt><dd>{status.feeds.market_sharpe.saved} / {status.total}</dd></div>
            <div><dt>夏普最近抓取（北京时间）</dt><dd>{status.feeds.market_sharpe.last_observed
              ? beijingTime(status.feeds.market_sharpe.last_observed) : '暂无'}</dd></div>
            {coverage && <div><dt>持仓收益净值校验</dt><dd>{coverage.ready ? '已通过'
              : `${coverage.fund_count} 只基金仍有 ${coverage.date_count} 个净值日期待补齐`}</dd></div>}
            <div><dt>本次启动的行情外部请求</dt><dd>{status.upstream_requests}</dd></div>
          </dl>
          {coverage?.ready === false && <p className="login-market-note">
            {status.finals_mode ? '退出决赛模式后可继续补采。' : '补齐后即可开启决赛模式。'}
            {coverage.examples.map(({ code, date }) => `${code}（${date}）`).join('、')}
          </p>}
          {status.last_error && !status.finals_mode && <p className="login-market-note">部分行情补采失败，后台会重试。</p>}
        </>}
        <button className="login-market-primary" disabled={busy || waitingForCoverage}>{!status ? '查看行情状态'
          : status.finals_mode ? '退出决赛模式并恢复补采' : '开启决赛模式'}</button>
      </form>
      {error && <p role="alert" className="login-market-error">{error}</p>}
    </section>
  </Modal>;
}
