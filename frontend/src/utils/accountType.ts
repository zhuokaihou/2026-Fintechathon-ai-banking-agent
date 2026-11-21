/** Card type shown beside an account in payment and collection forms. */
export function cardTypeLabel(accountType: string): string {
  if (accountType === 'savings' || accountType === 'checking') return 'debit';
  if (accountType === 'credit') return 'credit';
  return accountType;
}

/** 转账/付款申请的付款账户只能是借记类账户；信用账户不能转出（与银行端校验一致）。 */
export function canPayTransfer(accountType: string): boolean {
  return accountType === 'savings' || accountType === 'checking';
}
