import test from 'node:test';
import assert from 'node:assert/strict';
import { AUTHENTICATION_EXPIRED_EVENT, expireRequestSession, isSessionAuthenticationFailure } from '../src/utils/sessionAuthentication.ts';

const denied = (detail: unknown) => ({ response: { status: 401, data: { detail } } });

test('只有登录令牌错误被视为会话过期', () => {
  assert.equal(isSessionAuthenticationFailure(denied('无效的认证令牌')), true);
  assert.equal(isSessionAuthenticationFailure(denied({ code: 'TOKEN_EXPIRED' })), true);
  assert.equal(isSessionAuthenticationFailure(denied({ code: 'TOTP_INVALID' })), false);
  assert.equal(isSessionAuthenticationFailure(denied('验证码错误')), false);
});

test('当前登录只受该会话发出的认证请求影响', () => {
  const previousStorage = Object.getOwnPropertyDescriptor(globalThis, 'localStorage');
  const previousWindow = Object.getOwnPropertyDescriptor(globalThis, 'window');
  const saved = new Map([['token', 'current-session'], ['bank-user', 'current-user']]);
  const events = new EventTarget();
  let expired = 0;
  events.addEventListener(AUTHENTICATION_EXPIRED_EVENT, () => expired++);
  Object.defineProperty(globalThis, 'localStorage', { configurable: true, value: {
    getItem: (key: string) => saved.get(key) ?? null,
    removeItem: (key: string) => saved.delete(key),
  } });
  Object.defineProperty(globalThis, 'window', { configurable: true, value: events });
  try {
    const error = denied({ code: 'INVALID_TOKEN' });
    assert.equal(expireRequestSession(error, 'Bearer older-session'), false);
    assert.equal(expireRequestSession(error, undefined), false);
    assert.equal(expireRequestSession(denied({ code: 'TOTP_INVALID' }), 'Bearer current-session'), false);
    assert.deepEqual([...saved], [['token', 'current-session'], ['bank-user', 'current-user']]);
    assert.equal(expired, 0);

    assert.equal(expireRequestSession(error, 'Bearer current-session'), true);
    assert.equal(saved.size, 0);
    assert.equal(expired, 1);
    assert.equal(expireRequestSession(error, 'Bearer current-session'), false);
    assert.equal(expired, 1);
  } finally {
    if (previousStorage) Object.defineProperty(globalThis, 'localStorage', previousStorage);
    else Reflect.deleteProperty(globalThis, 'localStorage');
    if (previousWindow) Object.defineProperty(globalThis, 'window', previousWindow);
    else Reflect.deleteProperty(globalThis, 'window');
  }
});
