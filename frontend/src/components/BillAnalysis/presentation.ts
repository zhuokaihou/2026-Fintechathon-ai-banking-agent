import type { Anomaly } from '../../services/bills';

export const labels: Record<string, string> = {
  dining: '餐饮', shopping: '购物', transport: '交通', entertainment: '娱乐',
  subscription: '订阅', education: '学习', other: '其他',
};

const categoryColors: Record<string, string> = {
  dining: '#ba552a',
  shopping: '#6652bc',
  transport: '#25769f',
  entertainment: '#aa4672',
  subscription: '#867114',
  education: '#158271',
  other: '#65738a',
};

export function categoryColor(category?: string | null, label?: string) {
  const key = category ?? Object.keys(labels).find(code => labels[code] === label);
  return key && Object.prototype.hasOwnProperty.call(categoryColors, key) ? categoryColors[key] : categoryColors.other;
}

export const money = (fen: number) => (fen / 100).toLocaleString('zh-CN', {style: 'currency', currency: 'CNY'});
export const signedMoney = (fen: number) => fen > 0 ? `+${money(fen)}` : money(fen);

export const anomalyGroups = [
  ['check_first', '优先核对'],
  ['attention', '值得关注'],
  ['recurring', '有周期记录的大额支出'],
] as const;

export function anomalyPriority(item: Anomaly) {
  return item.priority ?? (item.kind === 'duplicate' ? 'check_first' : 'attention');
}
