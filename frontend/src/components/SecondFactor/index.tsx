import { useEffect, useLayoutEffect, useRef, useState } from 'react';
import * as bank from '../../services/bank';
import { useSecurityStatus } from '../../services/securityState';

interface SecondFactorProps {
  purpose: bank.SmsPurpose;
  referenceId: string;
  factor: bank.SecondFactor | null;
  onChange: (factor: bank.SecondFactor | null) => void;
  onCode: (code: string) => void;
  disabled?: boolean;
}

const errorMessage = (error: unknown) =>
  (error as { response?: { data?: { detail?: { message?: string } } } })?.response?.data?.detail?.message || '短信发送失败，请稍后重试';

export function SecondFactor(props: SecondFactorProps) {
  return <MethodPicker key={props.purpose + ':' + props.referenceId} {...props} />;
}

function MethodPicker({ purpose, referenceId, factor, onChange, onCode, disabled }: SecondFactorProps) {
  const {trade_locked: locked} = useSecurityStatus();
  const [method, setMethod] = useState<bank.SecondFactor['method'] | null>(null);
  const [challenge, setChallenge] = useState<bank.SmsChallenge | null>(null);
  const [sending, setSending] = useState(false);
  const [remaining, setRemaining] = useState(0);
  const [resendAt, setResendAt] = useState(0);
  const [feedback, setFeedback] = useState('');
  const [message, setMessage] = useState('');
  const request = useRef(0);
  const off = disabled || locked;

  useLayoutEffect(() => {
    onChange(null);
    onCode('');
    setMethod(null);
    setChallenge(null);
    setMessage('');
    setFeedback('');
    setSending(false);
    return () => { request.current++; };
  }, [locked, onChange, onCode]);

  useEffect(() => {
    if (!resendAt) return;
    const tick = () => {
      const seconds = Math.max(0, Math.ceil((resendAt - Date.now()) / 1000));
      setRemaining(seconds);
      if (!seconds) setResendAt(0);
    };
    tick();
    const timer = window.setInterval(tick, 250);
    return () => window.clearInterval(timer);
  }, [resendAt]);

  function choose(next: typeof method) {
    request.current++;
    setMethod(next);
    setFeedback('');
    setMessage('');
    onCode('');
    if (next === 'totp') onChange({ method: 'totp' });
    else if (next === 'sms' && challenge) onChange({ method: 'sms', challengeId: challenge.challenge_id });
    else onChange(null);
  }

  async function send() {
    if (off || sending || remaining) return;
    const id = ++request.current;
    setSending(true);
    setFeedback('');
    setMessage('');
    onCode('');
    try {
      const sent = await bank.sendSms(purpose, referenceId);
      if (id !== request.current) return;
      setChallenge(sent);
      onChange({ method: 'sms', challengeId: sent.challenge_id });
      setFeedback(`验证码已发送至 ${sent.phone_masked}，${Math.ceil(sent.expires_in / 60)} 分钟内有效。`);
      setRemaining(sent.resend_after);
      setResendAt(Date.now() + sent.resend_after * 1000);
    } catch (error) {
      if (id === request.current) setFeedback(errorMessage(error));
    } finally {
      if (id === request.current) setSending(false);
    }
  }

  async function showInbox() {
    if (off || sending || factor?.method !== 'sms') return;
    const id = ++request.current;
    try {
      const inbox = await bank.smsDevInbox(factor.challengeId);
      if (id === request.current) setMessage(inbox[0]?.content || '暂无本次操作的模拟短信');
    } catch {
      if (id === request.current) setMessage('模拟短信收件箱暂不可用');
    }
  }

  return <div className="second-factor">
    {locked && <p className="hint" role="status">交易已安全锁定，请等待恢复后重新确认和验证。</p>}
    {!method && <div className="second-factor-actions" role="group" aria-label="验证方式">
      <button type="button" disabled={off} onClick={() => choose('totp')}>验证器</button>
      <button type="button" disabled={off} onClick={() => choose('sms')}>短信验证码</button>
    </div>}
    {method === 'totp' && <p className="hint">请打开 Google Authenticator（或其他OTP验证器），输入当前显示的 6 位验证码。</p>}
    {method === 'sms' && <>
      <div className="second-factor-actions">
        <button type="button" disabled={off || sending || remaining > 0} onClick={send}>
          {remaining ? remaining + 's后可重发' : sending ? '发送中…' : '获取验证码'}
        </button>
        <button type="button" disabled={off || sending || factor?.method !== 'sms'} onClick={showInbox}>查看模拟短信</button>
      </div>
      {feedback && <p className="hint" role="status">{feedback}</p>}
      {message && <p className="hint" role="status">{message}</p>}
    </>}
    {method && <button type="button" className="factor-change" disabled={off || sending} onClick={() => choose(null)}>更换验证方式</button>}
  </div>;
}
