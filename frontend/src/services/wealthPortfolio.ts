export {wealthFeedback as portfolioExplanation} from '../utils/wealthFeedback';
export function percentToRatio(text: string): string {
  if (!/^\d+(\.\d+)?$/.test(text)) throw new Error('百分比应为非负十进制数');
  const [whole, fraction = ''] = text.split('.'); const digits = (whole + fraction).replace(/^0+/, '') || '0';
  const scale = fraction.length + 2; const padded = digits.padStart(scale + 1, '0');
  if (BigInt(digits) > 100n * 10n ** BigInt(fraction.length)) throw new Error('单项百分比不能超过100%');
  return padded.slice(0, -scale) + '.' + padded.slice(-scale);
}
export function ratioToPercent(text: string): string {
  const [a, b = ''] = text.split('.'); const digits = a + b.padEnd(2, '0'); const split = a.length + 2;
  const tail = digits.slice(split).replace(/0+$/, '');
  return (digits.slice(0, split).replace(/^0+(?=\d)/, '') || '0') + (tail ? '.' + tail : '');
}
export {isIntegerPercentageRatio} from '../utils/wealthPercent';
export function fenRatio(fen: number, total: number): string {
  if (!Number.isSafeInteger(fen) || !Number.isSafeInteger(total) || total <= 0) throw new Error('金额不是有效整数分');
  if (!fen) return '0'; if (fen === total) return '1';
  let scale = 28; while (BigInt(fen) * 10n ** BigInt(scale) / BigInt(total) < 10n ** 27n) scale++;
  const n = BigInt(fen) * 10n ** BigInt(scale), d = BigInt(total); let q = n / d;
  if (n % d * 2n > d || n % d * 2n === d && q % 2n === 1n) q++;
  const digits = q.toString().padStart(scale + 1, '0'); return digits.slice(0, -scale) + '.' + digits.slice(-scale);
}
export function ratioFen(text: string, total: number): bigint | null {
  const [a, b = ''] = text.split('.'); const n = BigInt(a + b) * BigInt(total), d = 10n ** BigInt(b.length);
  return n % d === 0n ? n / d : null;
}
