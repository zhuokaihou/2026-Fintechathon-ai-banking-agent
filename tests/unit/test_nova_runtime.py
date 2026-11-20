"""The phase-one runtime keeps task state from bank facts and scopes tools."""
from dataclasses import replace
from types import SimpleNamespace
import json

import pytest
import pytest_asyncio
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from backend.app.models import Base
from backend.app.models.nova_conversation import NovaConversationORM
from backend.app.models.nova_task import NovaSessionORM
from backend.app.models.wealth import WealthConversationORM, WealthPlanORM
from backend.app.services.ai import nova_runtime, task_flow
from backend.app.services.ai import nova
from backend.app.services.ai import debug_trace, planning_knowledge
from backend.app.services.ai.wealth_agent import wealth_tools
from backend.app.services.ai import wealth_agent
from backend.app.services.ai import wealth_cards
from backend.app.services.ai.nova_tools import ToolContext
from backend.app.schemas.nova import PageContext


@pytest_asyncio.fixture
async def context():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    async with session_factory() as db:
        db.add(NovaConversationORM(conversation_id="test-session", user_id="u1", title_ciphertext="test"))
        await db.commit()
        yield ToolContext("u1", db, PageContext(), original_message="查询", request_id="r1",
                          session_id="test-session")
    await engine.dispose()


def test_legacy_wealth_excerpts_are_not_returned_in_cards():
    legacy = {'nova_session_id': 'test-session', 'command': {
        'kind': 'planning', 'cash_yuan': '100', 'cash_quote': '投入100元',
        'name_query_quote': '某产品', 'amount_quotes': ['100元'],
        'redemption_quote': '赎回一半', 'advance_quote': '继续'}}
    row = SimpleNamespace(session_id='NW-legacy', version=1, data=legacy)
    card = wealth_cards.view(row)
    assert card['command'] == {'kind': 'planning', 'cash_yuan': '100'}
    assert legacy['command']['cash_quote'] == '投入100元'


@pytest.mark.asyncio
async def test_inspect_active_tasks_reuses_session_view(context, monkeypatch):
    async def session_view(*_args):
        return {
            'transfer_tasks': [
                {'chat_task_id': 'transfer-1', 'status': 'COLLECTING', 'recipient': '张三'},
                {'chat_task_id': 'transfer-done', 'status': 'SUCCEEDED'},
            ],
            'collection_cards': [{'collection_id': 'collection-1', 'status': 'DRAFT',
                                  'requested_names': ['张三'], 'selected_payer_user_ids': ['u2'],
                                  'card': {'card_id': 'collection-1', 'missing_fields': ['收款金额'],
                                           'awaiting_user': []}}],
            'card_operations': [{'entry_id': 'card-1', 'action': 'card_lock',
                                 'operation': {'status': 'PENDING', 'card_id': 'C1'}}],
            'subscription_tasks': [{'entry_id': 'subscription-1',
                                    'subscription': {'status': 'ACTIVE', 'merchant_name': '音乐会员'}}],
            'calendar_tasks': [{'entry_id': 'calendar-1', 'kind': 'mutation',
                                'status': 'PENDING', 'action': 'create'}],
            'shop_tasks': [{'entry_id': 'shop-1', 'shop': 'merchant',
                            'order': {'status': 'AWAITING_PAYMENT', 'order_id': 'O1',
                                      'product_name': '商品'}}],
            'payment_request_tasks': [{'entry_id': 'payment-1', 'action': 'create',
                                       'requests': [{'payment_request_id': 'P1', 'status': 'PENDING'}]}],
        }

    monkeypatch.setattr(nova_runtime, 'get_session', session_view)
    active = await nova_runtime.inspect_active_tasks(context)
    tasks = {task['id']: task for task in active['unfinished_execute_tasks']}
    assert set(tasks) == {'transfer-1', 'collection-1', 'card-1', 'subscription-1',
                          'calendar-1', 'shop-1', 'payment-1'}
    assert tasks['transfer-1']['type'] == 'execute'
    assert tasks['collection-1']['description']['payer_count'] == 1
    assert tasks['collection-1']['description']['required_fields'] == ['收款金额']
    assert tasks['card-1']['description']['card_id'] == 'C1'
    assert tasks['shop-1']['description']['order_id'] == 'O1'
    assert 'current_transfer_tasks' not in active


@pytest.mark.asyncio
async def test_saved_task_card_draft_is_visible_in_next_model_status(context, monkeypatch):
    await task_flow.save(context, None, {'input_drafts': {
        'collection:collection-1': {'selected': ['u2'], 'amount': '100 ',
                                    'phone': '13800000000', 'card': '1234567890123456'},
    }})

    async def session_view(*_args):
        return {'collection_cards': [{
            'collection_id': 'collection-1', 'status': 'DRAFT',
            'requested_names': [], 'selected_payer_user_ids': [], 'amount_fen': None,
            'contacts': [{'user_id': 'u2', 'label': '李四', 'name': '李四'}],
        }]}

    monkeypatch.setattr(nova_runtime, 'get_session', session_view)
    active = await nova_runtime.inspect_active_tasks(context)
    description = active['unfinished_execute_tasks'][0]['description']
    assert description['unsubmitted_form'] == {
        'selected': ['u2'], 'amount': '100 ', 'selected_payer_labels': ['李四'],
        'phone_entered': True, 'card_entered': True,
    }


def test_wealth_tools_expose_structured_main_model_arguments():
    from backend.app.services.ai.wealth_read_tools import READ_TOOL_NAMES
    from backend.app.services.ai.task_cards import CARD_TYPES
    # 理财写卡统一走 manage_task_card；理财自身只保留规划讨论与只读查询。
    assert set(wealth_tools())=={'discuss_wealth_planning',*READ_TOOL_NAMES}
    definition=nova.TOOL_REGISTRY['manage_task_card']['schema']['function']
    assert '理财子模型' not in definition['description'] and 'wealth_purchase' in definition['description']
    assert {'category','name_query','items','advance'} <= set(CARD_TYPES['wealth_purchase'].changes.model_fields)
    assert definition['parameters']['additionalProperties'] is False


@pytest.mark.asyncio
async def test_wealth_tool_validates_model_arguments_and_keeps_authenticated_context(context,monkeypatch):
    from backend.app.services.ai.task_cards import wealth as wealth_card
    seen=[]
    async def capture(arguments,tool_context):
        seen.append({'arguments':arguments.model_dump(),'user_id':tool_context.user_id,
                     'message':tool_context.original_message})
        return {'reply':'ok','wealth_cards':[]}
    monkeypatch.setattr(wealth_card.tools,'purchase_task',capture)
    monkeypatch.setattr(wealth_card,'_cards',lambda _cc: _empty())
    for payload in ({},{'category':'bond_fund'}):
        await nova.execute_tool({'function':{'name':'manage_task_card','arguments':json.dumps(
            {'action':'create','card_type':'wealth_purchase',**({'wealth_purchase':payload} if payload else {})})}},
            replace(context,session_id='S1',request_id='R1'))
        assert seen[-1]['arguments']['action']=='create'
        assert seen[-1]['user_id']=='u1' and seen[-1]['message']=='查询'
    for raw in ('{}','[]','null','{bad json','{"user_id":"other"}','{"arguments":{}}',
                '{"action":"create","card_type":"wealth_purchase","wealth_purchase":{"user_id":"other"}}'):
        result=await nova.execute_tool({'function':{'name':'manage_task_card','arguments':raw}},context)
        assert result['error']=='INVALID_ARGUMENTS'


async def _empty():
    return []


@pytest.mark.asyncio
async def test_fallback_reply_is_sent_in_ordered_deltas():
    events = []

    async def on_event(event):
        events.append(event)

    reply = '已核验的银行卡信息会逐段显示。' * 5
    await nova._stream_reply(on_event, {'mode': 'model', 'reply': reply})
    assert len(events) > 1
    assert all(event['type'] == 'delta' for event in events)
    assert ''.join(event['text'] for event in events) == reply


@pytest.mark.asyncio
async def test_multiple_cards_reconcile_and_terminal_target_clears(context, monkeypatch):
    cards = [{"chat_task_id": name, "status": "COLLECTING", "recipient": name,
              "amount_fen": None, "form": {}, "missing_fields": ["amount"]}
             for name in ("card-1", "card-2")]

    async def bank(*args):
        return {"transfer_tasks": cards}

    monkeypatch.setattr(nova_runtime, "get_session", bank)
    first = await nova_runtime.llm_finish_tool(context, [])
    assert first["target_execute_task_ids"] == ["card-1", "card-2"]
    cards[0]["status"] = "CANCELLED"
    second = await nova_runtime.llm_finish_tool(context, [])
    assert second["target_execute_task_ids"] == ["card-2"]
    assert second["execute_tasks"][0]["completed"] is True
    cards[1]["status"] = "FAILED"
    third = await nova_runtime.llm_finish_tool(context, [])
    assert third["target_execute_task_ids"] == []


