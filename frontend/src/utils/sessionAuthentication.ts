export const AUTHENTICATION_EXPIRED_EVENT='bank-authentication-expired';
export const authenticationExpiredMessage='登录已过期，请重新登录后继续操作；已受理交易不受影响。';

let signingOutToken: string | null = null;

export function beginSignOut(): string | null {
  const token = localStorage.getItem('token');
  if (!token || signingOutToken === token) return null;
  signingOutToken = token;
  return token;
}

export function finishSignOut(token: string): void {
  if (signingOutToken === token) signingOutToken = null;
}

export function captureActiveSession(): () => boolean {
  const token = localStorage.getItem('token');
  return () => !!token && signingOutToken !== token && localStorage.getItem('token') === token;
}

/** Only login-session failures; an invalid MFA code must not log the user out. */
export function isSessionAuthenticationFailure(error:unknown):boolean {
  const response=(error as {response?:{status?:number;data?:{detail?:unknown}}})?.response;
  if (response?.status !== 401) return false;
  const detail = response.data?.detail;
  if (typeof detail === 'string') return ['请先登录','无效的认证令牌','令牌缺少用户信息','用户不存在'].includes(detail);
  return !!detail && typeof detail === 'object' && 'code' in detail &&
    ['AUTH_REQUIRED','TOKEN_EXPIRED','INVALID_TOKEN'].includes(String(detail.code));
}


/** An older request can finish after a new login. Only invalidate its own session. */
export function expireRequestSession(error: unknown, authorization: unknown): boolean {
  if (!isSessionAuthenticationFailure(error)) return false;
  const token = localStorage.getItem('token');
  if (!token || authorization !== 'Bearer ' + token) return false;
  localStorage.removeItem('token');
  localStorage.removeItem('bank-user');
  window.dispatchEvent(new Event(AUTHENTICATION_EXPIRED_EVENT));
  return true;
}
