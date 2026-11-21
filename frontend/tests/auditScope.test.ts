import test from 'node:test';
import assert from 'node:assert/strict';
import type { AuditEvent } from '../src/services/audit.ts';
import { actionLabel, evidenceSummary, outcomeLabel, outcomes } from '../src/components/Audit/view.ts';

function event(overrides: Partial<AuditEvent> = {}): AuditEvent {
  return {
    event_id: 'scope-event', schema_version: 1, trace_id: 'owned-trace', request_id: 'http-request',
    span_id: 'scope-span', parent_span_id: null, subject_user_id: 'owner', actor_id: 'owner', actor_type: 'user',
    domain: 'assistant', action: 'agent.scope_check', phase: 'decision', outcome: 'checked',
    permission_level: 'unknown', error_code: null, source_module: 'ai.scope_guard',
    occurred_at: '2026-11-21T07:00:00Z', recorded_at: '2026-11-21T07:00:00Z', duration_ms: 920,
    facts: {}, objects: [], legacy: false, ...overrides,
  };
}

test('相关但未接入的分类显示实际放行，不误显示为提前引导', () => {
  const row = event({ facts: { decision: 'pass_original', decision_type: 'guide', reason_code: 'adjacent_unavailable' } });
  assert.equal(actionLabel(row), 'NOVA 范围检查');
  assert.equal(outcomeLabel(row), '已放行');
  assert.deepEqual(evidenceSummary(row).slice(0, 2), ['分类：需说明服务范围', '依据：相关服务，当前尚未接入']);
});

test('范围引导与检查未完成分别显示，超时不被记成无关或安全违规', () => {
  assert.equal(outcomeLabel(event({ facts: { decision: 'scope_guidance', reason_code: 'off_topic' } })), '已做范围引导');
  const failed = event({ outcome: 'failed', error_code: 'SCOPE_TIMEOUT',
    facts: { decision: 'check_failed', decision_type: 'unknown', reason_code: 'check_incomplete' } });
  assert.equal(outcomeLabel(failed), '检查未完成');
  assert.ok(evidenceSummary(failed).includes('依据：未获得有效判断'));
  assert.ok(!evidenceSummary(failed).includes('依据：整体需求超出服务范围'));
});

test('摘要只显示受控分类及必要元数据，不采用原文、解释或未知原因代码', () => {
  const notes = evidenceSummary(event({ facts: {
    decision: 'pass_original', reason_code: 'unrecognised-prose', explanation: 'SECRET_REASON',
    message: 'SECRET_INPUT', prompt: 'SECRET_PROMPT', policy_version: 'nova-broad-adjacent-v0.3.1', model: 'deepseek-flash',
  } }));
  assert.ok(notes.includes('范围规则版本：nova-broad-adjacent-v0.3.1'));
  assert.ok(notes.includes('判断模型：deepseek-flash'));
  assert.ok(notes.includes('检查耗时：920 毫秒'));
  assert.doesNotMatch(notes.join(' '), /SECRET|unrecognised-prose/);
});

test('其他操作仍沿用原标签和依据，筛选所用结果枚举保持原样', () => {
  const row = event({ action: 'agent.security', outcome: 'blocked', error_code: 'PROMPT_INJECTION_BLOCKED',
    facts: { decision: 'pass_original', rule_id: 'nova-security-v1' } });
  assert.equal(actionLabel(row), '请求安全校验');
  assert.equal(outcomeLabel(row), '已阻止');
  assert.deepEqual(evidenceSummary(row), ['依据 nova-security-v1', '原因 PROMPT_INJECTION_BLOCKED']);
  assert.equal(outcomes.checked, '校验已完成');
  assert.equal(outcomes.failed, '失败');
  assert.equal(outcomeLabel(event({ facts: { decision: 'unrecognised' } })), '校验已完成');
});
