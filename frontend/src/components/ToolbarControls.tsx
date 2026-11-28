import { useEffect, useRef, useState } from 'react';

const paths = {
  hand: 'M7.2 13.7 5.1 7.3a1.35 1.35 0 0 1 2.6-.8l1.6 4.7-1.1-7a1.4 1.4 0 0 1 2.8-.4l1 6.5V3.3a1.4 1.4 0 0 1 2.8 0v7.2l2-5a1.4 1.4 0 0 1 2.6 1l-2.9 11.4a6.7 6.7 0 0 1-11.1 2l-5.4-6a1.5 1.5 0 0 1 2.1-2.1l3.4 2.9Z',
  headset: 'M4 14v-3a8 8 0 0 1 16 0v6a4 4 0 0 1-4 4h-3 M6 11H5a2 2 0 0 0-2 2v2a2 2 0 0 0 2 2h2v-6H6Zm12 0h1a2 2 0 0 1 2 2v2a2 2 0 0 1-2 2h-2v-6h1Z',
  expand: 'M14 4h6v6m0-6-7 7 M10 20H4v-6m0 6 7-7',
  collapse: 'M20 4l-7 7m0-6v6h6 M4 20l7-7m-6 0h6v6',
  authenticator: 'M12 3 4.5 6v5.4c0 4.3 3 7.7 7.5 9.6 4.5-1.9 7.5-5.3 7.5-9.6V6L12 3Zm-3.2 9 2.1 2.1 4.3-4.4',
  logout: 'M10 4H5a2 2 0 0 0-2 2v12a2 2 0 0 0 2 2h5 M9 12h12m-5-5 5 5-5 5',
  plus: 'M12 5v14M5 12h14',
  history: 'M4 9a8.5 8.5 0 1 1-.2 5M3 4v5h5 M12 7v5l3 2',
  chevron: 'm6 9 6 6 6-6',
  close: 'm6 6 12 12M6 18 18 6',
};

export function ToolbarIcon({ name }: { name: keyof typeof paths }) {
  return <svg aria-hidden="true" width="20" height="20" viewBox="0 0 24 24" fill="none"
    stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round">
    <path d={paths[name]} />
  </svg>;
}

export function useToolbarPopup<T extends string>() {
  const [view, setView] = useState<T | null>(null);
  const anchor = useRef<HTMLDivElement>(null);
  const trigger = useRef<HTMLButtonElement>(null);

  function closeAndFocus() {
    setView(null);
    trigger.current?.focus({ preventScroll: true });
  }

  useEffect(() => {
    if (!view) return;
    function outside(event: Event) {
      if (event.target instanceof Node && !anchor.current?.contains(event.target)) setView(null);
    }
    function escape(event: KeyboardEvent) {
      if (event.key === 'Escape' && !event.defaultPrevented) {
        event.preventDefault();
        closeAndFocus();
      }
    }
    document.addEventListener('pointerdown', outside);
    document.addEventListener('focusin', outside);
    document.addEventListener('keydown', escape);
    return () => {
      document.removeEventListener('pointerdown', outside);
      document.removeEventListener('focusin', outside);
      document.removeEventListener('keydown', escape);
    };
  }, [view]);
  return { view, setView, anchor, trigger, closeAndFocus };
}

export function AccountMenu({ name, bound, busy, onEnroll, onLogout }: {
  name: string; bound: boolean; busy: boolean; onEnroll: () => void; onLogout: () => void;
}) {
  const menu = useToolbarPopup<'account'>();
  return <div className="toolbar-popup-anchor" ref={menu.anchor}>
    <button type="button" className="profile-button" ref={menu.trigger} aria-label="账户菜单"
      title="账户菜单" aria-expanded={!!menu.view} aria-controls={menu.view ? 'account-menu' : undefined}
      onClick={() => menu.setView(menu.view ? null : 'account')}>{name.slice(0, 1)}</button>
    {menu.view && <div id="account-menu" className="toolbar-dropdown" role="group" aria-label="账户操作">
      <button type="button" disabled={busy} onClick={() => { menu.closeAndFocus(); onEnroll(); }}>
        <ToolbarIcon name="authenticator" />{bound ? '已绑定验证器' : '绑定验证器'}
      </button>
      <button type="button" className="toolbar-logout" onClick={() => { menu.closeAndFocus(); onLogout(); }}>
        <ToolbarIcon name="logout" />退出登录
      </button>
    </div>}
  </div>;
}
