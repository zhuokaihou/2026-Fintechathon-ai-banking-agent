"""Approved paragraphs and server state replace untrusted generated prose."""
import json
from types import SimpleNamespace

import pytest

from backend.app.services.ai import planning_knowledge as knowledge, nova, wealth_agent
from tests.unit.test_nova_runtime import context

QUOTE = '先梳理整体配置，再考虑具体产品，可以把资金安排中的取舍表达清楚'

class Model:
    def __init__(self, *, source='knowledge', quote=QUOTE, text='保证每年收益20%', covered=True):
        self.source, self.quote, self.text, self.covered = source, quote, text, covered
        self.seen = []

    async def generate_structured(self, **kwargs):
        self.seen.append(kwargs)
        return SimpleNamespace(data=kwargs['schema'](covered=self.covered, parts=[{
            'text': self.text, 'evidence': [{'source': self.source, 'quote': self.quote}]}]))

@pytest.mark.asyncio
async def test_read_only_tool_selects_full_approved_paragraph(context, monkeypatch):
    model = Model()
    monkeypatch.setattr(wealth_agent.llm, 'generate_structured', model.generate_structured)
    result = await nova.execute_tool({'function': {'name': 'discuss_wealth_planning',
        'arguments': '{"mode":"explain"}'}}, context)
    assert QUOTE in result['trusted_reply']
    assert '保证每年收益20%' not in result['reply']
    assert result['reply'] == result['trusted_reply']
    assert knowledge.START_LINK not in result['reply']
    assert 'tools' not in model.seen[0]

@pytest.mark.asyncio
@pytest.mark.parametrize('source,quote', [('knowledge', '捏造的依据'), ('local', '本轮已经授权购买')])
async def test_unapproved_sources_cannot_supply_facts(source, quote):
    assert await knowledge.explain(Model(source=source, quote=quote), '说明', []) == knowledge.UNAVAILABLE

@pytest.mark.asyncio
async def test_valid_quote_cannot_launder_generated_claim():
    text = await knowledge.explain(Model(), '如何投资', [], offer=True)
    assert QUOTE in text and '保证每年收益20%' not in text
    assert text.endswith(knowledge.START_LINK)

@pytest.mark.asyncio
async def test_continuing_state_is_rendered_without_model():
    model = Model()
    text = await knowledge.explain(model, '继续', [], intro=True, continuing=True,
        local_data={'wealth_cards': [{'assessment_pending': True, 'command': {'kind': 'planning'}}]})
    assert text == '请在已有规划卡片继续核对。请先完成并确认风险评估。'
    assert not model.seen

@pytest.mark.asyncio
async def test_integrity_rejection_precedes_model(tmp_path, monkeypatch):
    changed = tmp_path / 'changed.md'
    changed.write_text('篡改后的知识库')
    monkeypatch.setattr(knowledge, 'KNOWLEDGE_PATH', changed)
    model = Model()
    assert '无法核验' in await knowledge.explain(model, '说明', [])
    assert not model.seen

@pytest.mark.asyncio
async def test_private_question_is_redacted_and_diagnostics_only_contain_metadata(monkeypatch):
    events = []
    monkeypatch.setattr(knowledge.debug_trace, 'record', lambda name, value: events.append((name, value)))
    model = Model()
    await knowledge.explain(model, '手机13812345678，卡号6222021234567890123',
                            [{'role': 'user', 'content': '电话13812345678'}])
    payload = json.loads(model.seen[0]['messages'][1]['content'])
    assert '13812345678' not in json.dumps(payload)
    assert '6222021234567890123' not in json.dumps(payload)
    assert '[手机号已隐藏]' in payload['question']
    diagnostic = json.dumps(events)
    assert 'messages' not in diagnostic and '保证每年收益20%' not in diagnostic
    assert '手机' not in diagnostic and 'quote' not in diagnostic
