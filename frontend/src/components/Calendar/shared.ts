import * as bank from '../../services/bank';

export function errorMessage(error: unknown, fallback = '日历暂时不可用，请稍后重试') {
  const detail = (error as { response?: { data?: { detail?: string | { message?: string } | { msg?: string }[] } } })?.response?.data?.detail;
  if (typeof detail === 'string') return detail;
  if (Array.isArray(detail)) return detail[0]?.msg || '请检查填写的信息';
  if (detail?.message) return detail.message;
  return error instanceof Error ? error.message : fallback;
}

export const yuanText = (fen: number) => `¥${(fen / 100).toLocaleString('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;

/** 撤销定时转账；执行中的转账可能只记录撤销请求。 */
export const cancelTransfer = (task: bank.TaskSnapshot) => bank.cancelTask(task, crypto.randomUUID());
