/** 金额先换成整数“分”再格式化，显示为千分位、两位小数；未知值显示“—”，不按 0 处理。 */
const group = (digits: string) => digits.replace(/\B(?=(\d{3})+(?!\d))/g, ',');

export function formatFen(fen: number | null | undefined): string {
  if (fen === null || fen === undefined || !Number.isFinite(fen)) return '—';
  const value = Math.round(fen);
  const abs = Math.abs(value);
  const body = `¥${group(Math.floor(abs / 100).toString())}.${(abs % 100).toString().padStart(2, '0')}`;
  return value < 0 ? `−${body}` : body;
}

export function formatYuan(yuan: number | null | undefined): string {
  if (yuan === null || yuan === undefined || !Number.isFinite(yuan)) return '—';
  return formatFen(Math.round(yuan * 100));
}

/** 卡号统一显示为“6222 **** 8842”。 */
export function maskCard(cardNumber: string | null | undefined): string {
  if (!cardNumber) return '—';
  const compact = cardNumber.replace(/\s+/g, '');
  const masked = compact.match(/^(\d{4})\*+(\d{4})$/);
  if (masked) return `${masked[1]} **** ${masked[2]}`;
  return /^\d{8,}$/.test(compact) ? `${compact.slice(0, 4)} **** ${compact.slice(-4)}` : compact;
}

/** 用户填写的金额字符串（如任务卡草稿里的 "300" / "1200.5"）；无法解析时原样显示。 */
export function formatYuanText(value: string): string {
  const yuan = Number(value);
  return value.trim() !== '' && Number.isFinite(yuan) ? formatYuan(yuan) : `¥${value}`;
}

/** 表单里输入的元金额转成整数分；不是至多两位小数的正数时返回 null。不经过浮点运算。 */
export function yuanTextToFen(value: string): number | null {
  const match = value.trim().match(/^(\d{1,10})(?:\.(\d{1,2}))?$/);
  if (!match) return null;
  const fen = Number(match[1]) * 100 + Number((match[2] ?? '').padEnd(2, '0'));
  return fen > 0 ? fen : null;
}

/** 整数分转成表单中可编辑的元金额文本，例如 12340 → "123.4"。 */
export function fenToYuanText(fen: number | null | undefined): string {
  if (fen === null || fen === undefined || !Number.isFinite(fen)) return '';
  const cents = (fen % 100).toString().padStart(2, '0').replace(/0+$/, '');
  return Math.floor(fen / 100).toString() + (cents ? `.${cents}` : '');
}
