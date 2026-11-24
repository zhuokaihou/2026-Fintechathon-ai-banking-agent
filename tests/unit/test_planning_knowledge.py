"""Planning knowledge stays in the wealth tool; citations here refer to local knowledge."""
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import httpx

from backend.app.services.ai import nova, nova_runtime, planning_knowledge as knowledge, wealth_agent
from backend.app.services.ai.llm import LLMService
from tests.unit.test_nova_runtime import context

GENERATED = '理财规划可以先梳理资金的流动性与投资安排，帮助你看清各部分的取舍。'
QUOTE = '先梳理整体配置，再考虑具体产品，可以把资金安排中的取舍表达清楚：哪些部分需要保持流动性，哪些部分用于较稳健的投资，哪些部分愿意承担更大的波动。'


class Model:
    def __init__(self, *, covered=True, parts=None):
        self.covered = covered
        self.parts = parts if parts is not None else [{'text': GENERATED, 'evidence': [{'source': 'knowledge', 'quote': QUOTE}]}]
        self.seen = []

    async def generate_structured(self, **kwargs):
        self.seen.append(kwargs)
        schema = kwargs['schema']
        assert schema is knowledge.KnowledgeAnswer
        return SimpleNamespace(data=schema(covered=self.covered, parts=self.parts))


@pytest.mark.asyncio
async def test_planning_explanation_is_a_read_only_wealth_tool(context, monkeypatch):
    model = Model()
    monkeypatch.setattr(wealth_agent.llm, 'generate_structured', model.generate_structured)
    result = await nova.execute_tool({'function': {'name': 'discuss_wealth_planning',
        'arguments': '{"mode":"explain"}'}}, context)
    assert result['trusted_reply'] == GENERATED
    assert knowledge.START_LINK not in result['reply']
    assert 'discuss_wealth_planning' in nova_runtime._phase_tools(nova.TOOL_REGISTRY)
    payload = json.loads(model.seen[0]['messages'][1]['content'])
    assert json.loads(payload['authorized_local_data_text']) == {
        'phase': 'followup', 'active_wealth_tasks': []}


@pytest.mark.asyncio
async def test_uncovered_and_fabricated_facts_are_not_rendered():
    result = await knowledge.explain(Model(covered=False, parts=[]), '知识库之外的问题', [])
    assert result == knowledge.UNAVAILABLE
    result = await knowledge.explain(Model(parts=[{'text':GENERATED,'evidence':[{'source':'knowledge','quote':QUOTE}]},
        {'text':'这个模型保证每年收益20%','evidence':[{'source':'knowledge','quote':'捏造的知识库依据'}]}]), '说明模型', [])
    assert GENERATED in result and '保证每年收益20%' not in result and knowledge.UNAVAILABLE in result


@pytest.mark.asyncio
async def test_local_evidence_is_scoped_to_supplied_data():
    phrase = '当前规划尚未选定产品'
    model = Model(parts=[{'text':'你当前还没有选择产品。','evidence':[{'source':'local','quote':phrase}]}])
    assert await knowledge.explain(model, '我的进度', [], local_data={'status':phrase}) == '你当前还没有选择产品。'
    assert await knowledge.explain(model, '他人的进度', []) == knowledge.UNAVAILABLE


@pytest.mark.asyncio
async def test_followup_renders_corresponding_generated_principle_and_keeps_evidence_internal():
    quote = '心理账户是资金组织的行为理论，分账户与整体协调是组合研究中的设计思路，凸优化和投影是数学计算方法。'
    text = '心理账户帮助解释不同资金用途；整体协调让各板块仍放在同一份资产结构中核对。'
    model = Model(parts=[{'text':text,'evidence':[{'source':'knowledge','quote':quote}]}])
    reply = await knowledge.explain(model, '心理账户和整体协调各有什么作用？',
        [{'role':'assistant','content':GENERATED}])
    assert reply == text
    assert quote not in reply and GENERATED not in reply
    assert knowledge.START_LINK not in reply
    assert json.loads(model.seen[0]['messages'][1]['content'])['phase'] == 'followup'


@pytest.mark.asyncio
async def test_diagnostics_match_the_actual_model_payload_and_final_prose(monkeypatch):
    events = []
    monkeypatch.setattr(knowledge.debug_trace, 'record', lambda name, value: events.append((name,value)))
    model = Model()
    reply = await knowledge.explain(model, '如何投资', [], offer=True)
    sent = next(value for name,value in events if name == 'planning_knowledge_input')
    saved = next(value for name,value in events if name == 'planning_knowledge_output')
    assert sent['messages'] == model.seen[0]['messages']
    assert saved['reply'] == reply == GENERATED + '\n\n' + knowledge.START_LINK
    assert saved['answer']['parts'][0]['text'] == GENERATED


@pytest.mark.asyncio
async def test_existing_planning_continues_without_restarting_or_appending_intro():
    text = '继续使用原规划卡片，请核对当前选择。'
    model = Model(parts=[{'text':text,'evidence':[{'source':'local','quote':'本轮沿用已有理财规划任务。'}]}])
    reply = await knowledge.explain(model, '继续核对', [{'role':'assistant','content':GENERATED}],
        intro=True, continuing=True, local_data={'wealth_cards':[]})
    assert reply == text
    payload = json.loads(model.seen[0]['messages'][1]['content'])
    assert payload['phase'] == 'active'
    assert '已确认启动理财规划' not in payload['authorized_local_data_text']


@pytest.mark.asyncio
@pytest.mark.parametrize('phase,options', [
    ('offer', {'offer':True}), ('followup', {}),
    ('started', {'intro':True}), ('active', {'intro':True,'continuing':True}),
])
async def test_actual_deepseek_http_payload_has_full_knowledge_and_generated_text_is_final(monkeypatch,phase,options):
    monkeypatch.setenv('LLM_API_KEY', 'isolated-test-key')
    monkeypatch.setenv('LLM_MODE', 'model')
    captured = []
    answer = {'covered':True, 'parts':[{'text':GENERATED,
        'evidence':[{'source':'knowledge','quote':QUOTE}]}]}
    def handler(request):
        body = json.loads(request.content)
        captured.append(body)
        return httpx.Response(200, json={'choices':[{'message':{'content':json.dumps(answer,ensure_ascii=False)},
                                                     'finish_reason':'stop'}]})
    client = LLMService(httpx.MockTransport(handler))
    history = [{'role':'assistant','content':'先前已介绍整体用途。'}]
    facts = {'status':'隔离测试：尚未选择产品'}
    try:
        reply = await knowledge.explain(client, '解释当前问题', history, local_data=facts, **options)
    finally:
        await client.aclose()
    body = captured[0]
    payload = json.loads(next(m['content'] for m in body['messages'] if m['role'] == 'user'))
    assert payload['knowledge'] == knowledge.KNOWLEDGE_PATH.read_text(encoding='utf-8')
    assert payload['question'] == '解释当前问题' and payload['phase'] == phase
    assert payload['recent_turns'] == history
    local = json.loads(payload['authorized_local_data_text'])
    assert local['status'] == facts['status'] and local['phase'] == phase
    if phase in {'started','active'}:
        assert local['stage_facts']
    assert body['response_format'] == {'type':'json_object'}
    assert 'tools' not in body
    assert reply == GENERATED + ('\n\n' + knowledge.START_LINK if phase == 'offer' else '')
    assert QUOTE not in reply


@pytest.mark.asyncio
async def test_planning_question_and_history_are_redacted_before_the_model(context, monkeypatch):
    """理财规划问答拿到的是只去掉验证码的原话；手机号、银行卡号在发给模型前必须隐藏。"""
    from dataclasses import replace
    model = Model()
    monkeypatch.setattr(wealth_agent.llm, 'generate_structured', model.generate_structured)
    leaky = replace(context, original_message='规划一下，我手机13812345678，卡号6222021234567890123',
                    conversation_history=[{'role': 'user', 'content': '上次说的卡 6222 0212 3456 7890 123'}])
    await nova.execute_tool({'function': {'name': 'discuss_wealth_planning',
        'arguments': '{"mode":"explain"}'}}, leaky)
    sent = model.seen[0]['messages'][1]['content']
    assert '13812345678' not in sent and '6222021234567890123' not in sent and '6222 0212' not in sent
    payload = json.loads(sent)
    assert '[手机号已隐藏]' in payload['question'] and '[银行卡号已隐藏]' in payload['question']
    assert '[银行卡号已隐藏]' in payload['recent_turns'][0]['content']
