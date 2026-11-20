"""Spoken replies use trusted card state and remain separate from text answers."""
import json
from types import SimpleNamespace

import pytest

from backend.app.services.ai import voice_reply
from backend.app.services.ai.llm import LLMError


@pytest.mark.asyncio
async def test_spoken_reply_receives_only_relevant_required_card_state(monkeypatch):
    observed = {}

    async def generate_structured(*, messages, schema, **kwargs):
        observed.update(json.loads(messages[1]['content']))
        return SimpleNamespace(data=schema(speech='还差收款金额，请在卡片上填写；备注可以不填。'))

    monkeypatch.setattr(voice_reply, 'get_mode', lambda: 'model')
    monkeypatch.setattr(voice_reply.llm, 'generate_structured', generate_structured)
    result = await voice_reply.compose('帮我发起收款', {
        'reply': '收款卡已准备，请填写金额。',
        'collection_cards': [
            {'origin_request_id': 'current', 'card': {'card_type': 'collection', 'status': 'DRAFT',
             'missing_fields': ['收款金额'], 'fields': {'optional_note': '生日快乐'}}},
            {'origin_request_id': 'old', 'card': {'card_type': 'collection', 'status': 'DRAFT',
             'missing_fields': ['付款人']}},
        ],
    }, 'current')
    assert result == '还差收款金额，请在卡片上填写；备注可以不填。'
    assert observed['current_cards'] == [{'kind': 'collection', 'status': 'DRAFT', 'missing_fields': ['收款金额']}]
    assert 'optional_note' not in json.dumps(observed, ensure_ascii=False)


@pytest.mark.asyncio
async def test_spoken_reply_model_failure_does_not_replace_text(monkeypatch):
    async def fail(**kwargs):
        raise LLMError('MODEL_UNAVAILABLE')

    monkeypatch.setattr(voice_reply, 'get_mode', lambda: 'model')
    monkeypatch.setattr(voice_reply.llm, 'generate_structured', fail)
    assert await voice_reply.compose('查余额', {'reply': '可用余额一千元'}) is None


@pytest.mark.asyncio
async def test_spoken_reply_offline_does_not_guess(monkeypatch):
    monkeypatch.setattr(voice_reply, 'get_mode', lambda: 'offline')
    assert await voice_reply.compose('转账', {'reply': '请稍后重试'}) is None


def test_wealth_voice_uses_the_same_required_fields_as_visible_card():
    wealth = {'task_id': 'NW-demo', 'version': 1, 'request_id': 'current',
              'command': {'kind': 'planning', 'products': []},
              'view_context': {'selection_hint': {'missing': ['growth'], 'description': '至少一只'}},
              'form': {}}
    assert voice_reply._relevant_cards({'wealth_cards': [wealth]}, 'current') == [{
        'kind': 'wealth_planning', 'status': 'DRAFT',
        'missing_fields': ['进取候选池至少选择一只产品'],
    }]
