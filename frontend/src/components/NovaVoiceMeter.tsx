import { useEffect, useRef } from 'react';

const BARS = [0, 1, 2, 3, 4, 5, 6, 7, 8];

export default function NovaVoiceMeter({ stream }: { stream: MediaStream | null }) {
  const meter = useRef<HTMLSpanElement>(null);
  useEffect(() => {
    if (!stream || typeof AudioContext === 'undefined' ||
        window.matchMedia('(prefers-reduced-motion: reduce)').matches) return;
    let context: AudioContext | undefined;
    let frame = 0;
    let disposed = false;
    const element = meter.current;
    if (!element) return;
    try {
      context = new AudioContext();
      const analyser = context.createAnalyser();
      analyser.fftSize = 1024;
      context.createMediaStreamSource(stream).connect(analyser);
      const samples = new Float32Array(analyser.fftSize);
      const bars = Array.from(element.children) as HTMLElement[];
      const levels = BARS.map(() => 0.2);
      const draw = (time: number) => {
        analyser.getFloatTimeDomainData(samples);
        const stride = Math.floor(samples.length / bars.length);
        for (const [index, bar] of bars.entries()) {
          let energy = 0;
          for (let i = index * stride; i < (index + 1) * stride; i++) energy += samples[i] ** 2;
          const movement = 0.27 + Math.sin(time / 180 + index * .75) * .1;
          const amplitude = Math.min(1, movement + Math.sqrt(energy / stride) * 5);
          levels[index] += (amplitude - levels[index]) * 0.28;
          bar.style.setProperty('--voice-level', String(levels[index]));
        }
        frame = requestAnimationFrame(draw);
      };
      const meterContext = context;
      void meterContext.resume().then(() => {
        if (disposed || meterContext.state !== 'running') return;
        element.dataset.live = 'true';
        draw(performance.now());
      }).catch(() => {});
    } catch { /* The timer and fallback rhythm still work without Web Audio. */ }
    return () => {
      disposed = true;
      cancelAnimationFrame(frame);
      if (context && context.state !== 'closed') void context.close().catch(() => {});
    };
  }, [stream]);

  return <span className="nova-voice-meter" ref={meter} aria-hidden="true">
    {BARS.map(index => <span key={index} style={{ animationDelay: `${index * -86}ms` }} />)}
  </span>;
}
