/** Focus the destination after its view has mounted and align its controls in the workspace. */
export function focusWorkspaceTarget(target: HTMLElement | string | null | undefined, region?: HTMLElement | null): boolean {
  const element = typeof target === 'string' ? document.getElementById(target) : target;
  if (!element?.getClientRects().length || getComputedStyle(element).visibility !== 'visible') return false;
  if (!element.matches('button, input, select, textarea, a[href], [tabindex]')) element.tabIndex = -1;
  element.focus({ preventScroll: true });
  const area = region?.getClientRects().length ? region : element;
  const header = document.querySelector('.bank-topbar')?.getBoundingClientRect().height ?? 0;
  const available = window.innerHeight - header - 32;
  area.scrollIntoView({ block: area.getBoundingClientRect().height > available ? 'start' : 'center', inline: 'nearest', behavior: 'instant' });
  return true;
}
