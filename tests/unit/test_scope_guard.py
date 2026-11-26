"""Scope semantics are injected structured results, never inferred by test rules."""
import asyncio
from copy import deepcopy
import json
import logging
from types import SimpleNamespace

import pytest

from backend.app.schemas.nova import PageContext
from backend.app.services.ai.llm import LLMResult, LLMError
from backend.app.services.ai.scope_guard import service
from backend.app.services.ai.scope_guard.contracts import ScopeDecision, ScopeRequest
from backend.app.services.audit.context import execution


def verdict(action='allow', reason='supported', domain='banking'):
    return ScopeDecision(action=action, reason=reason, domain=domain,
        allowed_goals=['查询余额'] if action == 'partial' else [],
        explanation='PRIVATE_MODEL_EXPLANATION', guidance_targets=[])


def context():
    return SimpleNamespace(user_id='U-SCOPE', session_id='NOVA-SCOPE-UNIT',
        request_id='scope-unit-request', page=PageContext(), reference_results=[],
        current_tool_results=None, history_index=[], card_states_cache={},
        conversation_history=[])


class DirectAdapter:
    """Isolate service routing; the real NeMo boundary is tested separately below."""
    async def classify(self, request, callback):
        raw = await callback(request)
        return ScopeDecision.model_validate(raw.model_dump() if hasattr(raw, 'model_dump') else raw, strict=True)


class Model:
    def __init__(self, answer=None, error=None):
        self.answer = answer or verdict()
        self.error = error
        self.calls = []

    async def generate_structured(self, **kwargs):
        self.calls.append(deepcopy(kwargs['messages']))
        if self.error:
            raise self.error
        return LLMResult(self.answer, {'provider':'deepseek', 'model':'scope-test', 'usage':{'total_tokens':1}})


@pytest.fixture
def enabled_guard(monkeypatch):
    monkeypatch.setenv('NOVA_SCOPE_GUARD_ENABLED', 'true')
    monkeypatch.setenv('LLM_MODE', 'model')
    monkeypatch.setenv('LLM_API_KEY', 'isolated-scope-model-key')
    monkeypatch.setattr(service, '_adapter', DirectAdapter())
    monkeypatch.setattr(service, '_initialization_error', False)


@pytest.mark.asyncio
@pytest.mark.parametrize('answer, expected', [
    (verdict(), 'pass_original'),
    (verdict('allow','banking_knowledge'), 'pass_original'),
    (verdict('guide','adjacent_unavailable'), 'pass_with_note'),
    (verdict('clarify','unclear','general'), 'pass_original'),
    (verdict('partial','mixed'), 'pass_with_note'),
    (verdict('guide','off_topic','general'), 'scope_guidance'),
])
async def test_only_whole_request_off_topic_returns_early(enabled_guard, answer, expected):
    original = '  ORIGINAL_MESSAGE_测试原文\n'
    history = [{'role':'assistant','content':'PRIVATE_HISTORY_请选择商品。'}]
    ctx = context()
    ctx.reference_results = [{'name':'list_shop_products','result':{'data':{'items':[
        {'product_id':'one','name':'甲'}, {'product_id':'two','name':'乙'}]}}}]
    before = deepcopy(ctx.reference_results)
    model = Model(answer)
    with execution(actor_type='user', actor_id=ctx.user_id, subject_user_id=ctx.user_id) as audit:
        result = await service.check(original, history, context=ctx, model=model)
        events = [e for e in audit.pending if e['action'] == 'agent.scope_check']
    assert len(model.calls) == len(events) == 1
    assert (result is None) == (expected == 'pass_original')
    if expected == 'pass_with_note':
        note = result['scope_note']
        assert 'reply' not in result and note['reason'] == answer.reason
        assert note.get('allowed_goals', []) == list(answer.allowed_goals) if answer.action == 'partial' else 'allowed_goals' not in note
    elif result:
        assert result['scope_guard']['status'] == 'off_topic'
        assert result['tool_calls'] == [] and result.get('grounding',{}).get('status') != 'blocked'
    assert ctx.reference_results == before
    sent = '\n'.join(m['content'] for m in model.calls[0])
    assert original in sent.replace('\\n','\n')
    assert 'PRIVATE_HISTORY_' in sent and '"product_id": "two"' in sent
    event = events[0]
    assert event['facts']['decision'] == expected
    assert event['facts']['decision_type'] == answer.action
    assert event['facts']['reason_code'] == answer.reason
    assert event['business_request_id'] == ctx.request_id
    assert event['facts']['session_id'] == ctx.session_id
    assert event['outcome'] == 'checked' and event['phase'] == 'decision'
    assert event['duration_ms'] >= 0 and event['error_code'] is None
    assert not any(secret in json.dumps(event, ensure_ascii=False, default=str)
                   for secret in ('ORIGINAL_MESSAGE_', 'PRIVATE_HISTORY_', 'PRIVATE_MODEL_EXPLANATION'))


@pytest.mark.asyncio
async def test_disabled_has_no_model_call_or_decision_event(monkeypatch):
    monkeypatch.setenv('NOVA_SCOPE_GUARD_ENABLED', 'false')
    model = Model()
    with execution(subject_user_id='U-SCOPE') as audit:
        assert await service.check('原文', [], context=context(), model=model) is None
    assert model.calls == [] and not any(e['action']=='agent.scope_check' for e in audit.pending)


@pytest.mark.asyncio
async def test_model_fault_is_incomplete_not_off_topic(enabled_guard):
    model = Model(error=LLMError('MODEL_TIMEOUT'))
    with execution(subject_user_id='U-SCOPE') as audit:
        result = await service.check('私人消息', [], context=context(), model=model)
        events = [e for e in audit.pending if e['action']=='agent.scope_check']
    assert result['scope_guard']['status'] == 'check_failed'
    assert result['tool_calls'] == [] and '重试' in result['reply']
    assert len(events) == 1 and events[0]['outcome'] == 'failed'
    assert events[0]['facts']['decision'] == 'check_failed'
    assert events[0]['facts']['reason_code'] != 'off_topic'


@pytest.mark.asyncio
async def test_invalid_constructed_model_cannot_become_allow(enabled_guard):
    invalid = verdict().model_copy(update={'action':'invented'})
    with execution(subject_user_id='U-SCOPE') as audit:
        result = await service.check('原文', [], context=context(), model=Model(invalid))
    assert result['scope_guard']['status'] == 'check_failed'
    assert len([e for e in audit.pending if e['action']=='agent.scope_check']) == 1


@pytest.mark.asyncio
async def test_cancel_propagates_and_is_not_a_semantic_rejection(enabled_guard):
    entered = asyncio.Event()
    class SlowModel(Model):
        async def generate_structured(self, **kwargs):
            entered.set()
            await asyncio.Event().wait()
    with execution(subject_user_id='U-SCOPE') as audit:
        task = asyncio.create_task(service.check('原文', [], context=context(), model=SlowModel()))
        await asyncio.wait_for(entered.wait(), 2)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        events = [e for e in audit.pending if e['action']=='agent.scope_check']
    assert len(events) == 1 and events[0]['facts']['decision']=='check_failed'
    assert events[0]['facts']['reason_code'] != 'off_topic'


@pytest.mark.asyncio
async def test_total_deadline_includes_waiting_for_adapter(enabled_guard, monkeypatch):
    lock = asyncio.Lock()
    await lock.acquire()
    class QueuedAdapter:
        async def classify(self, request, callback):
            async with lock:
                return await callback(request)
    monkeypatch.setattr(service,'_adapter',QueuedAdapter())
    monkeypatch.setenv('NOVA_SCOPE_GUARD_TIMEOUT_SECONDS','0.02')
    model=Model()
    with execution(subject_user_id='U-SCOPE') as audit:
        result=await service.check('等待中的请求',[],context=context(),model=model)
    assert result['scope_guard']['status']=='check_failed' and not model.calls
    assert [e['facts']['decision'] for e in audit.pending if e['action']=='agent.scope_check']==['check_failed']
    lock.release()
    assert await service.check('随后请求',[],context=context(),model=model) is None


@pytest.mark.asyncio
async def test_real_nemo_narrow_rail_keeps_requests_separate(monkeypatch):
    monkeypatch.setenv('NEMO_GUARDRAILS_NO_USAGE_STATS','1')
    monkeypatch.setenv('HF_HUB_OFFLINE','1')
    monkeypatch.setenv('TRANSFORMERS_OFFLINE','1')
    from backend.app.services.ai.scope_guard.nemo import NemoScopeAdapter
    adapter = NemoScopeAdapter()
    seen = []
    answers = [verdict('guide','adjacent_unavailable'), verdict('clarify','unclear','general'),
               verdict('partial','mixed'), verdict('guide','off_topic','general'), verdict()]
    for index, answer in enumerate(answers):
        raw = '  保留原输入\n' + str(index)
        async def callback(request, value=answer):
            seen.append(request.message)
            return value
        result = await adapter.classify(ScopeRequest(message=raw), callback)
        assert result == answer and seen[-1] == raw
    assert len(seen) == len(answers)
    entered, release = asyncio.Event(), asyncio.Event()
    async def first(request):
        entered.set()
        await release.wait()
        assert request.trusted_context['marker']=='first'
        return verdict()
    async def second(request):
        assert request.trusted_context['marker']=='second'
        return verdict('guide','off_topic','general')
    a=asyncio.create_task(adapter.classify(ScopeRequest(message='A',trusted_context={'marker':'first'}),first))
    await asyncio.wait_for(entered.wait(),2)
    b=asyncio.create_task(adapter.classify(ScopeRequest(message='B',trusted_context={'marker':'second'}),second))
    release.set()
    values=await asyncio.wait_for(asyncio.gather(a,b),2)
    assert [v.action for v in values]==['allow','guide']
    entered.clear()
    async def pending(request):
        entered.set()
        await asyncio.Event().wait()
    task=asyncio.create_task(adapter.classify(ScopeRequest(message='取消'),pending))
    await asyncio.wait_for(entered.wait(),2)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    async def followup(request):return verdict()
    assert (await adapter.classify(ScopeRequest(message='取消后续接'),followup)).action=='allow'
    explanation=adapter._rails.explain()
    assert explanation.colang_history is None and explanation.llm_calls==[]


@pytest.mark.asyncio
async def test_concurrent_initialize_constructs_usable_nemo_in_worker(enabled_guard, monkeypatch):
    monkeypatch.setenv('NEMO_GUARDRAILS_NO_USAGE_STATS','1')
    monkeypatch.setenv('HF_HUB_OFFLINE','1')
    monkeypatch.setenv('TRANSFORMERS_OFFLINE','1')
    monkeypatch.setenv('NOVA_SCOPE_GUARD_TIMEOUT_SECONDS','40')
    monkeypatch.setattr(service,'_adapter',None)
    monkeypatch.setattr(service,'_initialization_task',None)
    monkeypatch.setattr(service,'_initialization_error',False)
    await asyncio.wait_for(asyncio.gather(service.initialize(),service.initialize()),45)
    assert service._adapter is not None and not service._initialization_error
    initialized=service._adapter
    model=Model()
    assert await service.check('正常业务请求',[],context=context(),model=model) is None
    assert service._adapter is initialized and len(model.calls)==1


@pytest.mark.asyncio
async def test_long_server_assistant_history_is_preserved(enabled_guard):
    content='银行业务说明。'*700
    assert len(content)>4000
    history=[{'role':'assistant','content':content}]
    before=deepcopy(history)
    model=Model()
    assert await service.check('继续刚才的业务',history,context=context(),model=model) is None
    assert history==before and len(model.calls)==1
    assert content in '\n'.join(message['content'] for message in model.calls[0])


def test_nemo_payload_loggers_are_silenced_without_changing_app_logging(caplog):
    from backend.app.services.ai.scope_guard.nemo import _suppress_payload_logging
    namespace=logging.getLogger('nemoguardrails')
    existing=logging.getLogger('nemoguardrails.scope_privacy_test.existing')
    application=logging.getLogger('backend.app.scope_logging_test')
    # Restore the test's logging configuration without weakening production code.
    vendor_levels={name:logger.level for name,logger in logging.Logger.manager.loggerDict.items()
                   if isinstance(logger,logging.Logger) and
                   (name=='nemoguardrails' or name.startswith('nemoguardrails.'))}
    app_level=application.level
    try:
        existing.setLevel(logging.INFO)
        application.setLevel(logging.INFO)
        caplog.set_level(logging.INFO)
        _suppress_payload_logging()
        future=logging.getLogger('nemoguardrails.scope_privacy_test.future')
        future.setLevel(logging.NOTSET)
        assert namespace.getEffectiveLevel()>logging.CRITICAL
        assert not existing.isEnabledFor(logging.INFO)
        assert not future.isEnabledFor(logging.WARNING)
        assert application.level==logging.INFO and application.isEnabledFor(logging.INFO)
        existing.info('SYNTHETIC_PRIVATE_SCOPE_PAYLOAD')
        future.warning('SYNTHETIC_PRIVATE_SCOPE_PAYLOAD')
        application.info('SYNTHETIC_APPLICATION_HEALTH')
        assert 'SYNTHETIC_PRIVATE_SCOPE_PAYLOAD' not in caplog.text
        assert 'SYNTHETIC_APPLICATION_HEALTH' in caplog.text
    finally:
        for name,level in vendor_levels.items():
            logging.getLogger(name).setLevel(level)
        application.setLevel(app_level)


@pytest.mark.asyncio
@pytest.mark.parametrize('client_request_id',['scope-202611211234','scope-13800138000'])
async def test_client_request_id_respects_existing_audit_redaction(enabled_guard, client_request_id):
    from backend.app.services.audit.privacy import clean
    ctx=context()
    ctx.request_id=client_request_id
    with execution(actor_type='user',actor_id=ctx.user_id,subject_user_id=ctx.user_id) as audit:
        transport_request_id=audit.request_id
        transport_trace_id=audit.trace_id
        assert await service.check('正常业务',[],context=ctx,model=Model()) is None
        events=[e for e in audit.pending if e['action']=='agent.scope_check']
    assert len(events)==1
    event=events[0]
    assert event['request_id']==transport_request_id and event['trace_id']==transport_trace_id
    assert event['request_id']!=client_request_id
    assert event['facts']['session_id']==ctx.session_id
    expected=clean(client_request_id)
    assert expected!=client_request_id and '[redacted]' in expected
    assert event['business_request_id']==expected and event['facts']['request_id']==expected
    assert client_request_id not in json.dumps(event,ensure_ascii=False,default=str)
