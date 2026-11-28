from types import SimpleNamespace
from dataclasses import replace
from unittest.mock import AsyncMock
from datetime import datetime,timedelta,timezone

import pytest
from sqlalchemy import select,func

from tests.integration.test_wealth_bank import store
from tests.integration.test_nova_wealth import conversation,context
from backend.app.services.ai import wealth_agent as agent
from backend.app.services.ai import wealth_risk
from backend.app.schemas import wealth_agent as wealth_schemas
from backend.app.integrations.wealth_authorization import WealthPolicyError
from backend.app.services.bank import nova_conversations as chats
from backend.app.models.wealth import WealthConversationORM, WealthOrderORM
from backend.app.models.wealth_research import WealthChatRequestORM
from backend.app.models.nova_conversation import NovaConversationORM
from tests.support.wealth_bank import patch_wealth_bank


def fake_model(monkeypatch):
    monkeypatch.setattr(agent.llm,'generate_structured',AsyncMock(side_effect=AssertionError('理财工具不应调用子模型')))
    patch_wealth_bank(monkeypatch, lambda:SimpleNamespace(assets=AsyncMock(return_value={
        'context_id':'test','cash':[{'available_fen':123456,'account_type':'savings'}],
        'asset_summary':{'positions_market_value_fen':0,'total_assets_fen':123456}})))


@pytest.mark.asyncio
async def test_risk_tool_opens_form_and_accepts_grounded_partial_answer(store,monkeypatch):
    fake_model(monkeypatch)
    from backend.app.integrations import wealth_authorization as policy
    monkeypatch.setattr(policy,'latest_assessment',AsyncMock(return_value=None))
    async with store() as db:
        await conversation(db)
        opened=await wealth_risk.manage_risk(wealth_schemas.WealthRiskArguments(),context(db))
        card=opened['wealth_cards'][0]
        assert card['command']['kind']=='assessment' and card['assessment_pending']
        answer=wealth_schemas.WealthRiskArguments(action='answer',task_id=card['task_id'],answers={'payment':2})
        continued=await wealth_risk.manage_risk(answer,replace(context(db,'risk-answer'),
            original_message='财务支付能力选稳定结余'))
        assert continued['wealth_cards'][0]['view_context']['risk_answers']=={'payment':2}
        invalid=wealth_schemas.WealthRiskArguments(action='answer',task_id=card['task_id'],answers={'missing':2})
        with pytest.raises(WealthPolicyError):
            await wealth_risk.manage_risk(invalid,replace(context(db,'risk-invalid'),original_message='其他内容'))


@pytest.mark.asyncio
async def test_main_model_planning_arguments_open_card_without_submodel(store,monkeypatch):
    fake_model(monkeypatch)
    agent.llm.generate_structured.side_effect=AssertionError('理财工具不应调用子模型')
    async with store() as db:
        await conversation(db)
        result=await agent.manage(wealth_schemas.WealthPlanningArguments(kind='planning'),
            replace(context(db),original_message='想做理财规划'))
        assert result['wealth_cards'][0]['command']['kind']=='planning'
        agent.llm.generate_structured.assert_not_awaited()


@pytest.mark.asyncio
async def test_completed_risk_tool_shows_level_then_opens_reassessment(store,monkeypatch):
    fake_model(monkeypatch)
    from backend.app.integrations import wealth_authorization as policy
    valid=SimpleNamespace(confirmed_at=datetime.now(timezone.utc),
        expires_at=datetime.now(timezone.utc)+timedelta(days=20),result={'capacity_level':3})
    monkeypatch.setattr(policy,'latest_assessment',AsyncMock(return_value=valid))
    async with store() as db:
        await conversation(db)
        opened=await wealth_risk.manage_risk(wealth_schemas.WealthRiskArguments(),context(db))
        card=opened['wealth_cards'][0]
        assert 'R3' in opened['reply'] and card['command']['kind']=='assessment'
        assert not card['reassess_open'] and not card['assessment_pending']
        changed=await wealth_risk.manage_risk(wealth_schemas.WealthRiskArguments(action='reassess',task_id=card['task_id']),
            replace(context(db,'risk-reassess'),original_message='重新评估风险'))
        assert changed['wealth_cards'][0]['reassess_open']
        assert changed['wealth_cards'][0]['assessment_pending']
        from backend.app.services.ai.execution_queue import wealth_state
        assert await wealth_state(context(db),card['task_id'],'settled')=='waiting'
        valid.confirmed_at=datetime.now(timezone.utc)+timedelta(seconds=5)
        assert await wealth_state(context(db),card['task_id'],'settled')=='completed'


@pytest.mark.asyncio
async def test_risk_answers_can_be_submitted_and_confirmed_from_explicit_chat(store,monkeypatch):
    fake_model(monkeypatch)
    from backend.app.domain.wealth_risk import QUESTIONS
    answers={key:2 for key,_,_ in QUESTIONS}
    clauses=[f'{title}：{options[2]}' for _,title,options in QUESTIONS]
    message='；'.join(clauses)+'；我是成年人，具有完全民事行为能力。'
    async with store() as db:
        await conversation(db)
        submitted=await wealth_risk.manage_risk(wealth_schemas.WealthRiskArguments(action='submit',answers=answers,
            adult_declared=True),
            replace(context(db,'risk-submit'),original_message=message))
        assert '请由本人确认' in submitted['reply']
        assert submitted['wealth_cards'][0]['assessment_pending']
        confirmed=await wealth_risk.manage_risk(wealth_schemas.WealthRiskArguments(action='confirm',
            task_id=submitted['wealth_cards'][0]['task_id'],confirm_requested=True),
            replace(context(db,'risk-confirm'),original_message='确认本次风险评估结果'))
        assert '已确认风险评估等级' in confirmed['reply']
        assert not confirmed['wealth_cards'][0]['assessment_pending']


@pytest.mark.asyncio
async def test_main_model_can_advance_existing_form_with_grounded_free_phrase(store,monkeypatch):
    fake_model(monkeypatch)
    agent.llm.generate_structured.side_effect=AssertionError('理财子模型不得运行')
    async with store() as db:
        await conversation(db)
        db.add(WealthConversationORM(session_id='NW-advance',user_id='U1',version=1,data={
            'nova_session_id':'NOVA-test-session','request_id':'old','context_id':'test',
            'command':{'kind':'planning','products':[]},'closed':False}))
        await db.commit()
        args=wealth_schemas.WealthPlanningArguments(kind='planning',task_id='NW-advance',
            advance='continue')
        result=await agent.manage(args.model_copy(update={'stage':'selected'}),replace(context(db,'new-advance'),
            original_message='我们接着核对选择'))
        assert result['wealth_cards'][0]['instruction']['stage']=='selected'
        assert result['wealth_cards'][0]['instruction']['action']=='continue'


@pytest.mark.asyncio
async def test_delete_is_owner_scoped_purges_linked_cache_and_preserves_bank_facts(store):
    async with store() as db:
        await conversation(db)
        db.add_all([
            WealthConversationORM(session_id='NW-delete',user_id='U1',version=1,data={'nova_session_id':'NOVA-test-session','action_session_ids':['WC-delete']}),
            WealthConversationORM(session_id='WC-delete',user_id='U1',version=1,data={'structured_actions':True}),
            WealthConversationORM(session_id='WC-keep',user_id='U1',version=1,data={'structured_actions':True}),
            WealthChatRequestORM(request_key='NWREQ-delete',user_id='U1',digest='x',status='COMPLETED',response={'session_id':'NOVA-test-session'},started_at=datetime.now(timezone.utc)),
        ])
        await db.commit()
        with pytest.raises(chats.ConversationError):await chats.remove(db,'U2','NOVA-test-session')
        await db.rollback()
        await chats.remove(db,'U1','NOVA-test-session')
        assert await db.get(NovaConversationORM,'NOVA-test-session') is None
        assert await db.get(WealthConversationORM,'NW-delete') is None
        assert await db.get(WealthConversationORM,'WC-delete') is None
        assert await db.get(WealthChatRequestORM,'NWREQ-delete') is None
        assert await db.get(WealthConversationORM,'WC-keep') is not None
        assert await db.scalar(select(func.count()).select_from(WealthOrderORM))==0
        with pytest.raises(Exception):await agent.manage(wealth_schemas.EmptyArguments(),context(db))
