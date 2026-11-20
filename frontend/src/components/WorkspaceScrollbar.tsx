import { useLayoutEffect, useRef, type PointerEvent } from 'react';

/** A viewport scroll thumb. The document still owns wheel and keyboard scrolling. */
export default function WorkspaceScrollbar() {
  const thumb = useRef<HTMLSpanElement>(null);
  const drag = useRef<{ pointer: number; y: number; top: number; scale: number }>();

  useLayoutEffect(() => {
    const element = thumb.current;
    const page = document.scrollingElement;
    if (!element || !page) return;
    const update = () => {
      const height = window.innerHeight;
      const limit = page.scrollHeight - height;
      element.hidden = limit <= 0 || document.body.style.overflow === 'hidden';
      if (element.hidden) return;
      const size = Math.min(height, Math.max(40, height * height / page.scrollHeight));
      element.style.height = `${size}px`;
      element.style.transform = `translateY(${Math.max(0, Math.min(1, page.scrollTop / limit)) * (height - size)}px)`;
    };
    const observer = new ResizeObserver(update);
    observer.observe(document.body);
    const overflow = new MutationObserver(update);
    overflow.observe(document.body, { attributes: true, attributeFilter: ['style'] });
    window.addEventListener('scroll', update, { passive: true });
    window.addEventListener('resize', update);
    update();
    return () => {
      observer.disconnect();
      overflow.disconnect();
      window.removeEventListener('scroll', update);
      window.removeEventListener('resize', update);
    };
  }, []);

  function start(event: PointerEvent<HTMLSpanElement>) {
    const page = document.scrollingElement;
    const travel = window.innerHeight - event.currentTarget.offsetHeight;
    if (event.button !== 0 || !page || travel <= 0) return;
    event.preventDefault();
    drag.current = { pointer: event.pointerId, y: event.clientY, top: page.scrollTop, scale: (page.scrollHeight - window.innerHeight) / travel };
    event.currentTarget.setPointerCapture(event.pointerId);
  }

  return <div className="workspace-scrollbar" aria-hidden="true">
    <span ref={thumb} className="workspace-scrollbar-thumb" hidden onPointerDown={start}
      onLostPointerCapture={() => { drag.current=undefined; }}
      onPointerMove={event => {
        const active=drag.current;
        if (active?.pointer===event.pointerId) window.scrollTo({ top:active.top+(event.clientY-active.y)*active.scale, behavior:'instant' });
      }}/>
  </div>;
}
