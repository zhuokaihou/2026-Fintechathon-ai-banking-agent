import { useEffect, useRef, useState, type ReactNode } from 'react';
import { getVoiceStatus, transcribeVoice, type VoiceStatus } from '../services/voice';
import { recordingMime, VOICE_MAX_BYTES, VOICE_MAX_SECONDS } from '../utils/voiceInput';
import NovaVoiceMeter from './NovaVoiceMeter';
import './novaVoice.css';

type Phase = 'idle' | 'permission' | 'recording' | 'processing';
type Notice = { text: string; temporary?: boolean };
type VoiceTextResult = 'draft' | 'sent' | 'queued' | 'too-long';
type HeldControl = number | 'space';

export default function NovaVoiceInput({ disabled, pushToTalk, interruptible = false, onText, onBusy, onStart, children }: {
  disabled: boolean;
  pushToTalk: boolean;
  /** NOVA 正在朗读回复：按住空格时优先打断朗读并开始收音。 */
  interruptible?: boolean;
  onText: (text: string, autoSend: boolean) => VoiceTextResult;
  onBusy: (busy: boolean) => void;
  onStart: () => void;
  children: (microphone: ReactNode, feedback: ReactNode, liveText: string) => ReactNode;
}) {
  const [phase, setPhase] = useState<Phase>('idle');
  const phaseRef = useRef<Phase>('idle');
  const [status, setStatus] = useState<VoiceStatus | null>(null);
  const [checking, setChecking] = useState(true);
  const [notice, setNotice] = useState<Notice | null>(null);
  const [seconds, setSeconds] = useState(0);
  const [liveText, setLiveText] = useState('');
  const live = useRef(true);
  const generation = useRef(0);
  const stream = useRef<MediaStream | null>(null);
  const recorder = useRef<MediaRecorder | null>(null);
  const request = useRef<AbortController | null>(null);
  const interim = useRef<AbortController | null>(null);
  const timer = useRef<ReturnType<typeof setInterval> | null>(null);
  const held = useRef<HeldControl | null>(null);
  const pendingTranscript = useRef<string | null>(null);
  const mic = useRef<HTMLButtonElement>(null);
  // 语音模式期间常驻的麦克风流：进入时打开一次，退出时关闭；每次按住只新建录音器。
  const warm = useRef<MediaStream | null>(null);
  const warming = useRef<Promise<MediaStream> | null>(null);
  const callbacks = useRef({ onText, onBusy, onStart });
  callbacks.current = { onText, onBusy, onStart };
  const supported = typeof window !== 'undefined' && window.isSecureContext &&
    !!navigator.mediaDevices?.getUserMedia && typeof MediaRecorder !== 'undefined';

  function openMicrophone() {
    return navigator.mediaDevices.getUserMedia({
      audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true },
    });
  }

  function warmMicrophone(): Promise<MediaStream> {
    if (warm.current?.getAudioTracks().some(track => track.readyState === 'live')) return Promise.resolve(warm.current);
    warm.current = null;
    if (!warming.current) {
      const pending: Promise<MediaStream> = openMicrophone().then(microphone => {
        if (warming.current !== pending) {
          microphone.getTracks().forEach(track => track.stop());
          throw new DOMException('麦克风已关闭', 'AbortError');
        }
        warming.current = null;
        warm.current = microphone;
        // 设备被拔出或被系统收回时丢弃常驻流，下次按住重新打开。
        microphone.getAudioTracks().forEach(track => {
          track.enabled = false;
          track.addEventListener('ended', () => {
            if (warm.current === microphone) warm.current = null;
          });
        });
        return microphone;
      }, error => {
        if (warming.current === pending) warming.current = null;
        throw error;
      });
      warming.current = pending;
    }
    return warming.current;
  }

  function closeWarm() {
    warming.current = null;
    warm.current?.getTracks().forEach(track => track.stop());
    warm.current = null;
  }

  function release() {
    if (timer.current) clearInterval(timer.current);
    timer.current = null;
    if (stream.current === warm.current) stream.current?.getAudioTracks().forEach(track => { track.enabled = false; });
    else stream.current?.getTracks().forEach(track => track.stop());
    stream.current = null;
  }

  function changePhase(next: Phase) {
    phaseRef.current = next;
    setPhase(next);
    callbacks.current.onBusy(next !== 'idle');
  }

  function cancel(message = '已取消语音输入。') {
    generation.current++;
    held.current = null;
    pendingTranscript.current = null;
    request.current?.abort();
    request.current = null;
    interim.current?.abort();
    interim.current = null;
    if (recorder.current?.state === 'recording') recorder.current.stop();
    recorder.current = null;
    release();
    if (live.current) {
      setLiveText('');
      changePhase('idle');
      setNotice(message ? { text: message, temporary: true } : null);
    }
  }

  async function check() {
    if (!supported) {
      setChecking(false);
      return;
    }
    const controller = new AbortController();
    request.current = controller;
    setChecking(true);
    try {
      const value = await getVoiceStatus(controller.signal);
      if (live.current && !controller.signal.aborted) setStatus(value);
    } catch {
      if (live.current && !controller.signal.aborted) setStatus({
        ready: false, message: '语音服务暂不可用，请重试。', max_seconds: VOICE_MAX_SECONDS, max_bytes: VOICE_MAX_BYTES,
      });
    } finally {
      if (request.current === controller) request.current = null;
      if (live.current && !controller.signal.aborted) setChecking(false);
    }
  }

  useEffect(() => {
    live.current = true;
    void check();
    return () => { live.current = false; cancel(''); closeWarm(); callbacks.current.onBusy(false); };
  }, []);

  useEffect(() => {
    if (!pushToTalk || !supported || !status?.ready) return;
    warmMicrophone().catch(error => {
      if (live.current && (error as { name?: string }).name === 'NotAllowedError') {
        setNotice({ text: '请在浏览器设置中允许麦克风权限后重试。' });
      }
    });
    return () => {
      if (phaseRef.current !== 'idle') cancel('');
      closeWarm();
    };
  }, [pushToTalk, status?.ready]);

  useEffect(() => {
    if (phaseRef.current !== 'idle') cancel('');
  }, [disabled, pushToTalk]);

  useEffect(() => {
    if (!notice?.temporary) return;
    const timeout = window.setTimeout(() => setNotice(current => current === notice ? null : current), 4000);
    return () => window.clearTimeout(timeout);
  }, [notice]);

  function deliver(text: string, autoSend: boolean) {
    const result = callbacks.current.onText(text, autoSend);
    setLiveText('');
    changePhase('idle');
    switch (result) {
      case 'sent':
      case 'queued':
        setNotice(null);
        break;
      case 'draft':
        setNotice({ text: '已填入转写文字，请检查后发送。', temporary: true });
        break;
      case 'too-long':
        setNotice({ text: '录音转写后的文字超过 2000 字，请缩短录音。' });
    }
  }

  async function start(autoSend: boolean, control?: HeldControl) {
    if (disabled || phaseRef.current !== 'idle' || !status?.ready) return;
    held.current = control ?? null;
    callbacks.current.onStart();
    const id = ++generation.current;
    setNotice(null);
    setLiveText('');
    setSeconds(0);
    changePhase('permission');
    try {
      const microphone = pushToTalk ? await warmMicrophone() : await openMicrophone();
      if (!live.current || generation.current !== id) {
        if (microphone !== warm.current) microphone.getTracks().forEach(track => track.stop());
        return;
      }
      stream.current = microphone;
      if (pushToTalk) microphone.getAudioTracks().forEach(track => { track.enabled = true; });
      const mime = recordingMime(type => MediaRecorder.isTypeSupported(type));
      const device = new MediaRecorder(microphone, mime ? { mimeType: mime } : undefined);
      recorder.current = device;
      const chunks: Blob[] = [];
      const started = Date.now();
      let size = 0;
      let tooLarge = false;
      let sampledAt = 0;
      let sampledSize = 0;
      let pendingSample: Promise<void> | null = null;
      const audioBlob = () => new Blob(chunks, { type: device.mimeType || mime || 'audio/webm' });
      const sampleTranscript = (elapsed: number) => {
        if (!autoSend || size === sampledSize || tooLarge || pendingSample || elapsed < 1300 ||
          elapsed - sampledAt < (elapsed > 12000 ? 3500 : 1500)) return;
        const controller = new AbortController();
        interim.current = controller;
        sampledAt = elapsed;
        sampledSize = size;
        pendingSample = transcribeVoice(audioBlob(), controller.signal, true).then(text => {
          if (live.current && generation.current === id && !controller.signal.aborted && phaseRef.current === 'recording') {
            setLiveText(text);
          }
        }).catch(() => {
          // A partial clip can be silent or incomplete. Final transcription still runs.
        }).finally(() => {
          if (interim.current === controller) interim.current = null;
          pendingSample = null;
        });
      };
      device.ondataavailable = event => {
        if (!event.data.size) return;
        size += event.data.size;
        if (size <= VOICE_MAX_BYTES) chunks.push(event.data);
        else {
          tooLarge = true;
          if (device.state === 'recording') device.stop();
        }
      };
      device.onerror = () => {
        if (live.current && generation.current === id) cancel('录音失败，请检查麦克风后重试。');
      };
      device.onstop = async () => {
        if (!live.current || generation.current !== id) return;
        recorder.current = null;
        release();
        if (tooLarge || !size) {
          cancel(tooLarge ? '录音超过 4 MB，请缩短录音。' : '录音为空，请重新录音。');
          return;
        }
        changePhase('processing');
        const controller = new AbortController();
        request.current = controller;
        try {
          // SenseVoice processes one sample at a time. Release submits the full clip after the current preview settles.
          await pendingSample;
          if (!live.current || generation.current !== id || controller.signal.aborted) return;
          const text = await transcribeVoice(audioBlob(), controller.signal);
          if (!live.current || generation.current !== id || controller.signal.aborted) return;
          if (autoSend && held.current !== null) {
            pendingTranscript.current = text;
            setLiveText(text);
          }
          else deliver(text, autoSend);
        } catch (error) {
          if (live.current && generation.current === id && !controller.signal.aborted) {
            const detail = (error as { response?: { data?: { detail?: { message?: string } } } }).response?.data?.detail;
            cancel(detail?.message || '转写失败，请检查网络后重试。');
          }
        } finally {
          if (request.current === controller) request.current = null;
        }
      };
      device.start(250);
      changePhase('recording');
      timer.current = setInterval(() => {
        const elapsed = Date.now() - started;
        setSeconds(Math.floor(elapsed / 1000));
        if (elapsed >= (VOICE_MAX_SECONDS - 0.5) * 1000 && device.state === 'recording') device.stop();
        else if (device.state === 'recording') sampleTranscript(elapsed);
      }, 200);
    } catch (error) {
      if (!live.current || generation.current !== id) return;
      cancel((error as { name?: string }).name === 'NotAllowedError'
        ? '请在浏览器设置中允许麦克风权限后重试。'
        : '无法打开麦克风，请检查设备后重试。');
    }
  }

  function stop() {
    if (recorder.current?.state === 'recording') recorder.current.stop();
  }

  function endHold(control: HeldControl) {
    if (held.current !== control) return;
    held.current = null;
    if (phaseRef.current === 'permission') cancel('麦克风尚未就绪，请按住再试。');
    else if (pendingTranscript.current !== null) {
      const text = pendingTranscript.current;
      pendingTranscript.current = null;
      deliver(text, true);
    } else stop();
  }

  useEffect(() => {
    if (!pushToTalk || disabled) return;
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.code !== 'Space' || event.altKey || event.ctrlKey || event.metaKey || event.isComposing ||
          event.defaultPrevented || !(event.target instanceof HTMLElement) ||
          document.querySelector('.app-modal-backdrop')) return;
      const composer = mic.current?.closest('.agent-compose');
      const target = event.target;
      const inComposer = !!composer?.contains(target);
      const editable = target.isContentEditable || !!target.closest('input, textarea, select, [contenteditable="true"]');
      const control = !!target.closest('button, a[href], [role="button"], summary');
      if (inComposer) {
        if (control && target !== mic.current) return;
      } else if (editable || (control && !interruptible)) return;
      // 语音回复播放中，焦点常落在页面空白处或朗读按钮上：只要不是在别处打字，按住空格就打断朗读开始收音。
      event.preventDefault();
      if (!event.repeat) void start(true, 'space');
    };
    const onKeyUp = (event: KeyboardEvent) => {
      if (event.code !== 'Space' || held.current !== 'space') return;
      event.preventDefault();
      endHold('space');
    };
    const lostFocus = () => {
      if (held.current !== null) cancel('');
    };
    const hidden = () => { if (document.hidden) lostFocus(); };
    const movedFocus = (event: FocusEvent) => {
      if (held.current === 'space' && event.target instanceof Node &&
          !mic.current?.closest('.agent-compose')?.contains(event.target)) cancel('');
    };
    window.addEventListener('keydown', onKeyDown);
    window.addEventListener('keyup', onKeyUp);
    window.addEventListener('blur', lostFocus);
    window.addEventListener('focusin', movedFocus);
    document.addEventListener('visibilitychange', hidden);
    return () => {
      window.removeEventListener('keydown', onKeyDown);
      window.removeEventListener('keyup', onKeyUp);
      window.removeEventListener('blur', lostFocus);
      window.removeEventListener('focusin', movedFocus);
      document.removeEventListener('visibilitychange', hidden);
    };
  }, [pushToTalk, disabled, status, interruptible]);

  const label = checking ? '正在检查语音服务'
    : !status?.ready && supported ? '重试语音服务'
    : pushToTalk ? '按住说话'
    : phase === 'recording' ? '结束录音'
    : phase === 'processing' ? '取消识别'
    : phase === 'permission' ? '取消打开麦克风' : '开始语音输入';
  const retry = !checking && status && !status.ready && supported;
  const message = !supported ? '当前浏览器无法录音，请使用支持麦克风的安全连接。'
    : phase === 'permission' ? '正在打开麦克风…'
    : phase === 'processing' ? '正在转写…'
    : notice?.text || (!status?.ready ? status?.message : '');

  const microphone = (
    <div className="nova-voice-accessory">
      <button ref={mic} type="button" className={`nova-voice-button${phase === 'recording' ? ' is-recording' : ''}`}
        disabled={disabled || checking || !supported} aria-label={label} aria-pressed={phase === 'recording'}
        onPointerDown={event => {
          if (!pushToTalk || retry || event.button !== 0 || phaseRef.current !== 'idle') return;
          event.currentTarget.setPointerCapture(event.pointerId);
          void start(true, event.pointerId);
        }}
        onPointerUp={event => endHold(event.pointerId)}
        onPointerCancel={event => { if (held.current === event.pointerId) cancel(''); }}
        onLostPointerCapture={event => { if (held.current === event.pointerId) cancel(''); }}
        onContextMenu={event => { if (pushToTalk) event.preventDefault(); }}
        onClick={() => {
          if (retry) void check();
          else if (!pushToTalk) {
            if (phase === 'recording') stop();
            else if (phase !== 'idle') cancel();
            else void start(false);
          }
        }}>
        <svg viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor" strokeWidth="1.8" aria-hidden="true">
          {retry ? <path d="M20 8a8 8 0 1 0 .6 7M20 3v5h-5" /> :
            <><rect x="9" y="2" width="6" height="13" rx="3" /><path d="M5 10v2a7 7 0 0 0 14 0v-2M12 19v3M8 22h8" /></>}
        </svg>
      </button>
    </div>
  );
  const feedback = phase === 'recording' ? (
      <div className="nova-voice-notice nova-voice-level" role="status">
        <span>正在录音</span><NovaVoiceMeter stream={stream.current} /><span className="nova-voice-time" aria-hidden="true">{seconds} 秒</span>
      </div>
  ) : message ? <div className="nova-voice-notice" role="status">{message}</div> : null;
  return children(microphone, feedback, liveText);
}
