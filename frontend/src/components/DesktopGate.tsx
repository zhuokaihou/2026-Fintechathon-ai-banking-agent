import { useLayoutEffect, useRef, useState, type ReactNode } from 'react';
import { createPortal } from 'react-dom';
import './desktopGate.css';

const desktopWindow = window.matchMedia('(min-width: 1101px) and (min-height: 600px)');
const clientHints = (navigator as Navigator & { userAgentData?: { mobile?: boolean } }).userAgentData;
const mobileDevice = clientHints?.mobile === true
  || /Android|iPhone|iPad|iPod|Windows Phone|Mobile/i.test(navigator.userAgent)
  || (/Macintosh/.test(navigator.userAgent) && navigator.maxTouchPoints > 1);

export default function DesktopGate({ children }: { children: ReactNode }) {
  const [supported, setSupported] = useState(desktopWindow.matches && !mobileDevice);
  const [started, setStarted] = useState(supported);
  const notice = useRef<HTMLHeadingElement>(null);

  useLayoutEffect(() => {
    const resize = () => {
      const allowed = desktopWindow.matches && !mobileDevice;
      setSupported(allowed);
      if (allowed) setStarted(true);
    };
    desktopWindow.addEventListener('change', resize);
    return () => desktopWindow.removeEventListener('change', resize);
  }, []);

  useLayoutEffect(() => {
    document.documentElement.toggleAttribute('data-desktop-unavailable', !supported);
    if (!supported) notice.current?.focus();
    return () => document.documentElement.removeAttribute('data-desktop-unavailable');
  }, [supported]);

  return <>
    {started && children}
    {!supported && createPortal(
      <main className="desktop-required">
        <h1 ref={notice} tabIndex={-1}>{mobileDevice ? '请使用电脑浏览器打开 NOVA' : '请放大浏览器窗口'}</h1>
        {!mobileDevice && <p>窗口至少需要 1101 × 600 像素。</p>}
      </main>,
      document.body,
    )}
  </>;
}

