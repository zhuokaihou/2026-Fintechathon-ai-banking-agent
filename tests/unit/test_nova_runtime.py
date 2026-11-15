"""The phase-one runtime keeps task state from bank facts and scopes tools."""
from dataclasses import replace
from types import SimpleNamespace
import json

import pytest
import pytest_asyncio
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


class FakeModel:
    def __init__(self, dependent: bool, names: list[str], calls: list[nova_runtime.PlannedCall]):
        self.dependent, self.names, self.calls = dependent, names, calls
        self.schemas = []

    async def generate_structured(self, **kwargs):
        schema = kwargs["schema"]
        self.schemas.append(schema)
        if schema is nova_runtime.DependencyDecision:
            message=json.loads(kwargs['messages'][1]['content'])['message']
            planning=any(c.name=='plan_wealth' and c.arguments.get('kind','planning')=='planning' for c in self.calls)
            return SimpleNamespace(data=schema(depends_on_prior_task=self.dependent, reason="context",
                planning_mode='start' if planning else 'none', start_quote=message if planning else None))
        if schema is planning_knowledge.KnowledgeAnswer:
            return SimpleNamespace(data=schema(covered=True,parts=[{'text':'本项目将资产配置组织为活钱、稳健、进取三个板块。','evidence':[{'source':'knowledge','quote':'本项目将资产配置组织为活钱、稳健、进取三个板块。'}]}]))
        if schema is nova_runtime.ToolSelection:
            return SimpleNamespace(data=schema(tool_names=self.names))
        return SimpleNamespace(data=schema(calls=self.calls))

    async def generate_text(self, **kwargs):
        reply = '模型根据工具结果给出的自然语言回复。'
        if kwargs.get('on_delta'):
            await kwargs['on_delta'](reply[:6])
            await kwargs['on_delta'](reply[6:])
        return SimpleNamespace(data=reply)


@pytest.mark.asyncio
@pytest.mark.parametrize('status,outcome,phase,balance_fen', [
    ('SUCCEEDED', 'SUCCEEDED', 'FINISHED', 7300),
    ('WAITING_CONFIRMATION', 'NONE', 'WAITING_CONFIRMATION', 8200),
])
async def test_current_transfer_facts_precede_planning_and_survive_final_reply(
        context, monkeypatch, status, outcome, phase, balance_fen):
    """Old assistant text cannot be the only transfer context before planning."""
    bank_task = {'chat_task_id': 'card-current', 'status': status,
                 'recipient': '合成收款人', 'amount_fen': 900, 'form': {},
                 'missing_fields': [], 'task': {
                     'task_id': 'bank-task-current', 'phase': phase, 'outcome': outcome,
                     'operation': {'operation_id': 'operation-current',
                                   'status': 'SUCCEEDED' if outcome == 'SUCCEEDED' else 'DRAFT',
                                   'bank_status': 'SUCCEEDED' if outcome == 'SUCCEEDED' else None,
                                   'amount_fen': 900}}}

    async def bank(*_args):
        return {'tasks': [bank_task]}

    calls = []

    async def read_only(call, _context):
        name = call['function']['name']
        calls.append(name)
        assert name == 'get_financial_overview', 'a reply must not execute funds'
        return {'source': 'accounts', 'amount_unit': 'fen',
                'data': {'totals': {'balance_fen': balance_fen}}}

    class ObservingModel(FakeModel):
        async def generate_structured(self, **kwargs):
            if kwargs['schema'] is nova_runtime.DependencyDecision:
                supplied = json.loads(kwargs['messages'][1]['content'])['system_status']
                facts = supplied['current_transfer_tasks']
                assert len(facts) == 1
                assert facts[0]['status'] == status
                assert 'operation' not in facts[0]
                assert 'description' not in facts[0]
                assert not supplied['recent_turns']
            return await super().generate_structured(**kwargs)

        async def generate_text(self, **kwargs):
            finish = json.loads(kwargs['messages'][-1]['content'].split('任务收尾状态：', 1)[1])
            assert finish['current_transfer_tasks'][0]['outcome'] == outcome
            assert finish['current_transfer_tasks'][0]['phase'] == phase
            assert any(str(balance_fen) in m['content'] and 'get_financial_overview' in m['content']
                       for m in kwargs['messages'])
            return await super().generate_text(**kwargs)

    monkeypatch.setattr(nova_runtime, 'get_session', bank)
    monkeypatch.setattr(nova, 'execute_tool', read_only)
    model = ObservingModel(True, ['get_financial_overview'], [
        nova_runtime.PlannedCall(name='get_financial_overview', arguments={})])
    result = await nova_runtime.chat('现在的实际余额是多少？', [
        {'role': 'assistant', 'content': '之前的转账仍待本人确认，尚未扣款。'}],
        context=context, model=model)
    assert calls == ['get_financial_overview']
    assert f'{balance_fen / 100:.2f} CNY' in result['reply']


def test_wealth_tools_expose_structured_main_model_arguments():
    assert set(wealth_tools())=={'assess_wealth_risk','plan_wealth','manage_wealth_positions','show_wealth_returns'}
    definition=wealth_tools()['plan_wealth']['schema']['function']
    assert '理财子模型' not in definition['description']
    assert {'kind','product_queries','candidate_indices','cash_yuan','advance'} <= set(definition['parameters']['properties'])
    assert definition['parameters']['additionalProperties'] is False
    assert '当前可见候选' in definition['description']


@pytest.mark.asyncio
async def test_wealth_tool_validates_model_arguments_and_keeps_authenticated_context(context,monkeypatch):
    async def capture(arguments,tool_context):
        return {'arguments':arguments.model_dump(),'user_id':tool_context.user_id,
                'message':tool_context.original_message}
    monkeypatch.setitem(nova.TOOL_REGISTRY,'plan_wealth',{
        **nova.TOOL_REGISTRY['plan_wealth'],'execute':capture})
    for payload in ({},{'kind':'recommend','category':'bond_fund'}):
        result=await nova.execute_tool({'function':{'name':'plan_wealth',
            'arguments':json.dumps(payload)}},context)
        assert result['arguments']['kind']==payload.get('kind','planning')
        assert result['user_id']=='u1' and result['message']=='查询'
    for raw in ('[]','null','{bad json','{"user_id":"other"}','{"arguments":{}}'):
        result=await nova.execute_tool({'function':{'name':'plan_wealth','arguments':raw}},context)
        assert result['error']=='INVALID_ARGUMENTS'


@pytest.mark.asyncio
async def test_wealth_tool_is_selected_and_registered_as_pending_card(context, monkeypatch):
    assert 'plan_wealth' in nova_runtime._phase_tools(nova.TOOL_REGISTRY)

    async def open_wealth_card(_arguments, tool_context):
        tool_context.db.add(WealthConversationORM(
            session_id='NW-TEST-WEALTH', user_id=tool_context.user_id, version=1,
            data={'nova_session_id': tool_context.session_id, 'request_id': tool_context.request_id,
                  'command': {'kind': 'planning'}, 'closed': False}))
        await tool_context.db.commit()
        return {'reply': '已打开理财规划任务卡。'}

    monkeypatch.setitem(nova.TOOL_REGISTRY, 'plan_wealth', {
        **nova.TOOL_REGISTRY['plan_wealth'], 'execute': open_wealth_card})
    model = FakeModel(False, ['plan_wealth'], [nova_runtime.PlannedCall(
        name='plan_wealth', arguments={})])
    result = await nova_runtime.chat('帮我做理财规划', [], model=model, context=context)
    assert any(item['name'] == 'plan_wealth' and item['result']['reply'] == '已打开理财规划任务卡。'
               for item in result['tool_calls'])
    finish = result['tool_calls'][-1]['result']
    assert finish['outcome'] == 'waiting_user'
    assert finish['target_execute_task_ids'] == ['NW-TEST-WEALTH']
    active = await nova_runtime.inspect_active_tasks(context)
    assert active['unfinished_execute_tasks'][0]['type'] == 'wealth'

    observed = []
    async def continue_wealth_card(_arguments, tool_context):
        observed.append(tool_context.wealth_task_id)
        return {'reply': '已续接原理财任务卡。'}

    monkeypatch.setitem(nova.TOOL_REGISTRY, 'plan_wealth', {
        **nova.TOOL_REGISTRY['plan_wealth'], 'execute': continue_wealth_card})
    followup = FakeModel(True, ['plan_wealth'], [nova_runtime.PlannedCall(
        name='plan_wealth', arguments={})])
    await nova_runtime.chat('继续这个理财规划', [], model=followup,
                            context=replace(context, request_id='r2', original_message='继续这个理财规划'))
    assert observed == ['NW-TEST-WEALTH']


@pytest.mark.asyncio
async def test_main_model_opens_planning_and_risk_form_without_wealth_submodel(context,monkeypatch):
    from unittest.mock import AsyncMock
    monkeypatch.setattr(wealth_agent.llm,'generate_structured',AsyncMock(
        side_effect=AssertionError('理财子模型不得运行')))
    monkeypatch.setattr(wealth_agent,'HttpWealthBankApi',lambda:SimpleNamespace(
        assets=AsyncMock(return_value={'context_id':'test'})))
    model=FakeModel(False,['plan_wealth'],[nova_runtime.PlannedCall(name='plan_wealth',arguments={})])
    result=await nova_runtime.chat('请开始理财规划',[],model=model,
        context=replace(context,original_message='请开始理财规划',request_id='risk-gated-request'))
    tool=next(item for item in result['tool_calls'] if item['name']=='plan_wealth')
    assert tool['result']['wealth_cards'][0]['command']['kind']=='planning'
    assert tool['result']['wealth_cards'][0]['assessment_pending']
    wealth_agent.llm.generate_structured.assert_not_awaited()


@pytest.mark.asyncio
async def test_trusted_planning_reply_skips_freeform_final_generation(context, monkeypatch):
    async def open_wealth_card(_arguments, tool_context):
        tool_context.db.add(WealthConversationORM(
            session_id='NW-TRUSTED-INTRO', user_id=tool_context.user_id, version=1,
            data={'nova_session_id':tool_context.session_id,'request_id':tool_context.request_id,
                  'command':{'kind':'planning'},'closed':False}))
        await tool_context.db.commit()
        return {'reply':'受控的投资模型介绍。','trusted_reply':'受控的投资模型介绍。'}

    monkeypatch.setitem(nova.TOOL_REGISTRY,'plan_wealth',{
        **nova.TOOL_REGISTRY['plan_wealth'],'execute':open_wealth_card})
    model=FakeModel(False,['plan_wealth'],[
        nova_runtime.PlannedCall(name='plan_wealth',arguments={})])
    async def unexpected_final(**_kwargs):
        raise AssertionError('理财规划回复不应再由主 Agent 自由生成')
    model.generate_text=unexpected_final
    result=await nova_runtime.chat('帮我做理财规划',[],model=model,context=context)
    assert '本项目将资产配置组织为活钱、稳健、进取三个板块。' in result['reply']
    assert '受控的投资模型介绍。' not in result['reply']


@pytest.mark.asyncio
async def test_settled_planning_card_does_not_block_new_planning(context):
    context.db.add_all([
        WealthPlanORM(plan_id='completed-planning-plan', user_id='u1', version=1,
                      status='COMPLETED', data={'stage':'BUY','items':[]}),
        WealthConversationORM(session_id='NW-old-planning', user_id='u1', version=1,
                              data={'nova_session_id':'test-session','command':{'kind':'planning'},
                                    'execution_plan_id':'completed-planning-plan','closed':False}),
    ])
    await context.db.commit()
    assert (await nova_runtime.inspect_active_tasks(context))['unfinished_execute_tasks'] == []
    assert await task_flow.active(context) is None
    cleared = await task_flow.focus(replace(context, wealth_task_id='NW-old-planning', wealth_stage='trade'))
    assert cleared.wealth_task_id is None and cleared.wealth_stage is None
    context.db.add(WealthConversationORM(session_id='NW-new-planning', user_id='u1', version=1,
                                        data={'nova_session_id':'test-session','command':{'kind':'planning'},
                                              'closed':False}))
    await context.db.commit()
    active = await nova_runtime.inspect_active_tasks(context)
    assert [task['id'] for task in active['unfinished_execute_tasks']] == ['NW-new-planning']
    assert (await task_flow.active(context))['id'] == 'NW-new-planning'


@pytest.mark.asyncio
async def test_calendar_query_skill_replans_after_search_and_list(context, monkeypatch):
    class CalendarModel:
        def __init__(self):
            self.round = 0
            self.planning_messages = []

        async def generate_structured(self, **kwargs):
            schema = kwargs['schema']
            if schema is nova_runtime.DependencyDecision:
                return SimpleNamespace(data=schema(depends_on_prior_task=False, reason='calendar query'))
            if schema is nova_runtime.ToolSelection:
                return SimpleNamespace(data=schema(tool_names=['search_calendar_events']))
            self.planning_messages.append(kwargs['messages'])
            name = ('search_calendar_events', 'list_calendar_events', 'get_calendar_event')[self.round]
            self.round += 1
            arguments = {'keyword': '会议'} if name == 'search_calendar_events' else {'event_id': 'CE1'} if name == 'get_calendar_event' else {}
            return SimpleNamespace(data=schema(calls=[nova_runtime.PlannedCall(name=name, arguments=arguments)]))

        async def generate_text(self, **kwargs):
            return SimpleNamespace(data='已根据实际日程核对。')

    observed = []
    async def execute(call, _context):
        name = call['function']['name']
        observed.append(name)
        if name == 'search_calendar_events':
            return {'data': {'items': [], 'total': 0}}
        if name == 'list_calendar_events':
            return {'data': {'items': [{'event_id': 'CE1', 'title': '项目会'}], 'total': 1}}
        return {'data': {'event_id': 'CE1', 'title': '项目会'}}

    monkeypatch.setattr(nova, 'execute_tool', execute)
    model = CalendarModel()
    await nova_runtime.chat('查询会议', [], model=model, context=context)
    assert observed == ['search_calendar_events', 'list_calendar_events', 'get_calendar_event']
    assert any('日历信息查询规则' in item['content'] for item in model.planning_messages[0])
    assert any('"total": 0' in item['content'] for item in model.planning_messages[1])
    assert any('CE1' in item['content'] for item in model.planning_messages[2])
    assert all('项目会' not in item['content'] for item in model.planning_messages[2])


@pytest.mark.asyncio
async def test_calendar_add_continues_after_time_read_and_opens_card(context):
    class CalendarAddModel(FakeModel):
        def __init__(self):
            super().__init__(False, ['get_current_time', 'manipulate_calender_event'], [])
            self.round = 0

        async def generate_structured(self, **kwargs):
            schema = kwargs['schema']
            if schema is nova_runtime.ToolSelection:
                return SimpleNamespace(data=schema(tool_names=self.names, draft_intents=[{
                    'tool': 'manipulate_calender_event', 'quote': '明天上午添加一个事件',
                    'arguments': {'action': 'add', 'start_date': '2026-10-28'},
                }]))
            if schema is nova_runtime.ToolPlan:
                self.round += 1
                call = (nova_runtime.PlannedCall(name='get_current_time', arguments={}) if self.round == 1 else
                        nova_runtime.PlannedCall(name='manipulate_calender_event', arguments={
                            'action': 'add', 'start_date': '2026-10-28'}))
                return SimpleNamespace(data=schema(calls=[call]))
            return await super().generate_structured(**kwargs)

    result = await nova_runtime.chat('明天上午添加一个事件', [], model=CalendarAddModel(),
                                     context=replace(context, original_message='明天上午添加一个事件'))
    assert [item['name'] for item in result['tool_calls'] if item['name'] in
            {'get_current_time', 'manipulate_calender_event'}] == ['get_current_time', 'manipulate_calender_event']
    row = await context.db.get(NovaSessionORM, context.session_id)
    assert len(row.state['calendar_tasks']) == 1
    assert row.state['calendar_tasks'][0]['changes'] == {'start_date': '2026-10-28'}


@pytest.mark.asyncio
async def test_calendar_add_never_claims_card_without_successful_tool_call(context):
    model = FakeModel(False, ['get_current_time', 'manipulate_calender_event'], [
        nova_runtime.PlannedCall(name='get_current_time', arguments={})])
    result = await nova_runtime.chat('明天上午添加一个事件', [], model=model, context=context)
    assert '尚未生成' in result['reply']
    assert not any(item['name'] == 'manipulate_calender_event' for item in result['tool_calls'])


@pytest.mark.asyncio
async def test_flower_purchase_reads_catalog_then_opens_order_form(context):
    model = FakeModel(False, ['prepare_shop_purchase'], [
        nova_runtime.PlannedCall(name='prepare_shop_purchase', arguments={'shop': 'flower'})])
    result = await nova_runtime.chat('想在花店买花', [], model=model, context=context)
    assert [item['name'] for item in result['tool_calls'] if item['name'] in
            {'list_shop_products', 'prepare_shop_purchase'}] == [
                'list_shop_products', 'prepare_shop_purchase']
    row = await context.db.get(NovaSessionORM, context.session_id)
    assert row.state['shop_tasks'][0]['shop'] == 'flower'
    assert row.state['shop_tasks'][0]['order_id'] is None
    assert result['tool_calls'][-2]['result']['data']['form_opened']


@pytest.mark.asyncio
async def test_flower_purchase_does_not_claim_order_card_without_tool(context):
    model = FakeModel(False, ['prepare_shop_purchase'], [
        nova_runtime.PlannedCall(name='list_shop_products', arguments={'shop': 'flower'})])
    result = await nova_runtime.chat('想在花店买花', [], model=model, context=context)
    assert '订单任务卡尚未生成' in result['reply']
    assert not any(item['name'] == 'prepare_shop_purchase' for item in result['tool_calls'])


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
async def test_chat_emits_only_rendered_evidence(context):
    events = []

    async def on_event(event):
        events.append(event)

    model = FakeModel(False, ['get_current_time'], [
        nova_runtime.PlannedCall(name='get_current_time', arguments={})])
    result = await nova.chat('现在几点？', [], model=model, context=context, on_event=on_event)
    assert 'Asia/Shanghai' in result['reply']
    assert '模型根据工具' not in str(events)
    assert ''.join(event['text'] for event in events if event['type'] == 'delta') == result['reply']
    assert result['grounding']['status'] == 'grounded'


@pytest.mark.asyncio
async def test_two_transfer_calls_use_distinct_receipts_and_latest_session_version(context, monkeypatch):
    observed = []

    async def execute(call, tool_context):
        observed.append((tool_context.request_id, tool_context.session_version))
        next_version = tool_context.session_version + 1
        return {"session_id": tool_context.session_id, "session_version": next_version,
                "tasks": [], "focus_task_id": f"card-{next_version}", "reply": "草稿已创建"}

    async def bank(*_args):
        return {"tasks": []}

    monkeypatch.setattr(nova, "execute_tool", execute)
    monkeypatch.setattr(nova_runtime, "get_session", bank)
    model = FakeModel(False, ["manage_transfer_task"], [
        nova_runtime.PlannedCall(name="manage_transfer_task", arguments={"action": "create"}),
        nova_runtime.PlannedCall(name="manage_transfer_task", arguments={"action": "create"}),
    ])
    result = await nova_runtime.chat("发起两笔转账", [], model=model, context=context)
    assert observed == [("r1", 0), ("r1-t2", 1)]
    assert result["session_version"] == 2


@pytest.mark.asyncio
async def test_read_turn_keeps_target_and_records_one_read_task(context, monkeypatch):
    cards = [{"chat_task_id": "card-1", "status": "COLLECTING", "recipient": "李四",
              "amount_fen": None, "form": {}, "missing_fields": ["amount"]}]

    async def bank(*args):
        return {"tasks": cards}

    monkeypatch.setattr(nova_runtime, "get_session", bank)
    await nova_runtime.llm_finish_tool(context, [])
    row, state = await nova_runtime._load(context)
    assert state["target_execute_task_ids"] == ["card-1"]

    model = FakeModel(False, ["get_current_time"],
                      [nova_runtime.PlannedCall(name="get_current_time", arguments={})])
    result = await nova_runtime.chat("现在几点？", [], model=model, context=context)
    assert [item["name"] for item in result["tool_calls"]] == [
        "describe_bank_capabilities", "inject_agent_tools", "get_current_time", "llm_finish_tool"]
    _, state = await nova_runtime._load(context)
    assert state["target_execute_task_ids"] == ["card-1"]
    assert len(state["read_tasks"]) == 1
    assert state["read_tasks"][0]["description"]["tool"] == "get_current_time"


@pytest.mark.asyncio
async def test_multiple_cards_reconcile_and_terminal_target_clears(context, monkeypatch):
    cards = [{"chat_task_id": name, "status": "COLLECTING", "recipient": name,
              "amount_fen": None, "form": {}, "missing_fields": ["amount"]}
             for name in ("card-1", "card-2")]

    async def bank(*args):
        return {"tasks": cards}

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


@pytest.mark.asyncio
async def test_collection_tool_is_available_without_inspection_call(context, monkeypatch):
    async def bank(*args):
        raise nova_runtime.ManagerError("missing", "SESSION_NOT_FOUND")

    monkeypatch.setattr(nova_runtime, "get_session", bank)
    model = FakeModel(False, ["manage_collection_request"],
                      [nova_runtime.PlannedCall(name="manage_collection_request", arguments={})])
    result = await nova_runtime.chat("向别人收款", [], model=model, context=context)
    assert any(t["name"] == "manage_collection_request" and
               t["result"].get("error") == "INVALID_ARGUMENTS" for t in result["tool_calls"])
    assert all(t["name"] != "inspect_collection_request" for t in result["tool_calls"])
    assert model.schemas[:3] == [nova_runtime.DependencyDecision,
                                 nova_runtime.ToolSelection, nova_runtime.ToolPlan]


@pytest.mark.asyncio
async def test_collection_create_opens_draft_after_contact_reads_exhaust_planning(context, monkeypatch):
    async def bank(*args):
        raise nova_runtime.ManagerError("missing", "SESSION_NOT_FOUND")

    calls = []

    async def execute(call, tool_context):
        name = call["function"]["name"]
        calls.append(name)
        if name == "list_contacts":
            return {"data": {"items": [{"name": "李四"}]}}
        assert call["function"]["arguments"] == '{"action": "create"}'
        tool_context.db.add(NovaSessionORM(session_id=tool_context.session_id,
            user_id=tool_context.user_id, version=0, state={"collection_cards": [{
                "collection_id": "collection-1", "status": "DRAFT",
                "requested_names": [], "selected_payer_user_ids": [],
                "amount_fen": None, "split_equally": False,
            }]}))
        await tool_context.db.commit()
        return {"collection_cards": [{"collection_id": "collection-1"}],
                "reply": "收款草稿已生成"}

    class ReadOnlyPlanner(FakeModel):
        async def generate_structured(self, **kwargs):
            schema = kwargs["schema"]
            if schema is nova_runtime.ToolSelection:
                return SimpleNamespace(data=schema(
                    tool_names=["list_contacts"], collection_action="create"))
            if schema is nova_runtime.ToolPlan:
                return SimpleNamespace(data=schema(calls=[nova_runtime.PlannedCall(
                    name="list_contacts", arguments={})]))
            return await super().generate_structured(**kwargs)

    monkeypatch.setattr(nova_runtime, "get_session", bank)
    monkeypatch.setattr(nova, "execute_tool", execute)
    result = await nova_runtime.chat("向联系人发起收款", [], model=ReadOnlyPlanner(False, [], []), context=context)
    assert calls == ["list_contacts", "manage_collection_request"]
    assert result["collection_cards"] == [{"collection_id": "collection-1"}]
    assert result["tool_calls"][-1]["result"]["outcome"] == "waiting_user"


@pytest.mark.asyncio
async def test_collection_plan_survives_native_read_only_decision(context, monkeypatch):
    async def bank(*args):
        raise nova_runtime.ManagerError("missing", "SESSION_NOT_FOUND")

    seen = []

    async def execute(call, _context):
        seen.append(call["function"]["name"])
        return {"collection_cards": [{"collection_id": "collection-2"}]}

    class NativeReadOnly(FakeModel):
        async def generate_with_tools(self, **kwargs):
            return SimpleNamespace(data={"tool_calls": [{"function": {
                "name": "list_contacts", "arguments": "{}"}}]})

    monkeypatch.setattr(nova_runtime, "get_session", bank)
    monkeypatch.setattr(nova, "execute_tool", execute)
    model = NativeReadOnly(False, ["list_contacts", "manage_collection_request"], [
        nova_runtime.PlannedCall(name="manage_collection_request", arguments={"action": "create"})])
    result = await nova_runtime.chat("发起收款申请", [], model=model, context=context)
    assert seen == ["manage_collection_request"]
    assert result["collection_cards"] == [{"collection_id": "collection-2"}]


@pytest.mark.asyncio
async def test_collection_reply_does_not_claim_card_without_collection_result(context, monkeypatch):
    async def bank(*args):
        raise nova_runtime.ManagerError("missing", "SESSION_NOT_FOUND")

    monkeypatch.setattr(nova_runtime, "get_session", bank)
    model = FakeModel(False, ["manage_collection_request"], [])
    result = await nova_runtime.chat("发起收款", [], model=model, context=context)
    assert "尚未生成" in result["reply"]
    assert result["tool_calls"][-1]["result"]["outcome"] == "tool_failed"


@pytest.mark.asyncio
async def test_card_operation_is_injected_as_execute_tool(context, monkeypatch):
    async def bank(*args):
        raise nova_runtime.ManagerError("missing", "SESSION_NOT_FOUND")

    seen = []

    async def execute(call, tool_context):
        seen.append(call["function"]["name"])
        if call["function"]["name"] == "list_cards":
            return {"data": {"items": [{"card_id": "C1"}]}}
        row = NovaSessionORM(session_id=tool_context.session_id, user_id=tool_context.user_id,
                             version=0, state={"card_operations": [{
                                 "entry_id": "card-entry-1", "origin_request_id": tool_context.request_id,
                                 "action": "card_lock", "card_id": None, "prefill": {},
                                 "notice": None, "operation_id": None, "closed": False,
                             }]})
        tool_context.db.add(row)
        await tool_context.db.commit()
        return {"source": "cards.operation_form", "data": {"form_opened": True, "executed": False}}

    monkeypatch.setattr(nova_runtime, "get_session", bank)
    monkeypatch.setattr(nova, "execute_tool", execute)
    model = FakeModel(False, ["preview_card_operation"], [
        nova_runtime.PlannedCall(name="preview_card_operation", arguments={"action": "card_lock"})])
    result = await nova_runtime.chat("锁定这张卡", [], model=model, context=context)
    assert "preview_card_operation" in nova_runtime._phase_tools(nova.TOOL_REGISTRY)
    assert seen == ["list_cards", "preview_card_operation"]
    assert any(item["name"] == "preview_card_operation" and not item["result"].get("error")
               for item in result["tool_calls"])
    finish = result["tool_calls"][-1]["result"]
    assert finish["outcome"] == "waiting_user"
    assert finish["target_execute_task_ids"] == ["card-entry-1"]
    assert finish["read_task_count"] == 1
    assert (await nova_runtime.inspect_active_tasks(context))["unfinished_execute_tasks"][0]["type"] == "card"


@pytest.mark.asyncio
async def test_subscription_operation_is_injected_and_recorded_as_execute_task(context, monkeypatch):
    async def bank(*args):
        raise nova_runtime.ManagerError('missing', 'SESSION_NOT_FOUND')

    async def execute(call, tool_context):
        assert call['function']['name'] == 'manage_subscription_task'
        assert call['function']['arguments'] == '{"action": "open", "merchant_name": "音乐会员"}'
        tool_context.db.add(NovaSessionORM(session_id=tool_context.session_id,
            user_id=tool_context.user_id, version=0, state={'subscription_tasks': [{
                'entry_id': 'sub-entry-1', 'origin_request_id': tool_context.request_id,
                'subscription_id': None, 'closed': False,
            }]}))
        await tool_context.db.commit()
        return {'source': 'subscriptions.cancel_request', 'data': {'form_opened': True, 'executed': False}}

    monkeypatch.setattr(nova_runtime, 'get_session', bank)
    monkeypatch.setattr(nova, 'execute_tool', execute)
    model = FakeModel(False, ['manage_subscription_task'], [
        nova_runtime.PlannedCall(name='manage_subscription_task',
                                 arguments={'action': 'open', 'merchant_name': '音乐会员'})])
    result = await nova_runtime.chat('取消音乐会员订阅', [], model=model, context=context)
    assert 'manage_subscription_task' in nova_runtime._phase_tools(nova.TOOL_REGISTRY)
    assert any(item['name'] == 'manage_subscription_task' and not item['result'].get('error')
               for item in result['tool_calls'])
    finish = result['tool_calls'][-1]['result']
    assert finish['target_execute_task_ids'] == ['sub-entry-1']
    assert finish['outcome'] == 'waiting_user'
    assert (await nova_runtime.inspect_active_tasks(context))['unfinished_execute_tasks'][0]['type'] == 'subscription'


@pytest.mark.asyncio
async def test_card_read_is_followed_by_operation_call(context, monkeypatch):
    async def bank(*args):
        raise nova_runtime.ManagerError("missing", "SESSION_NOT_FOUND")

    seen = []

    async def execute(call, tool_context):
        name = call["function"]["name"]
        seen.append(name)
        return {"data": {"items": [{"card_id": "C1", "card_number": "****8842"}]}} if name == "list_cards" else {
            "source": "cards.operation_form", "data": {"form_opened": True, "executed": False}}

    class ReadThenOperate(FakeModel):
        def __init__(self):
            super().__init__(False, ["list_cards", "preview_card_operation"], [])
            self.plans = 0

        async def generate_structured(self, **kwargs):
            if kwargs["schema"] is nova_runtime.ToolSelection:
                return SimpleNamespace(data=nova_runtime.ToolSelection(tool_names=self.names, draft_intents=[{
                    'tool': 'preview_card_operation', 'quote': '锁定尾号8842的卡',
                    'arguments': {'action': 'card_lock'},
                }]))
            if kwargs["schema"] is nova_runtime.ToolPlan:
                self.plans += 1
                call = (nova_runtime.PlannedCall(name="list_cards", arguments={}) if self.plans == 1
                        else nova_runtime.PlannedCall(name="preview_card_operation",
                                                      arguments={"action": "card_lock", "card_id": "C1"}))
                return SimpleNamespace(data=nova_runtime.ToolPlan(calls=[call]))
            return await super().generate_structured(**kwargs)

    monkeypatch.setattr(nova_runtime, "get_session", bank)
    monkeypatch.setattr(nova, "execute_tool", execute)
    await nova_runtime.chat("锁定尾号8842的卡", [], model=ReadThenOperate(),
                            context=replace(context, original_message="锁定尾号8842的卡"))
    assert seen == ["list_cards", "preview_card_operation"]


@pytest.mark.asyncio
async def test_model_can_cancel_existing_card_task_without_opening_another_form(context):
    context.db.add(NovaSessionORM(session_id=context.session_id, user_id=context.user_id,
        version=0, state={'card_operations': [{
            'entry_id': 'pending-card', 'origin_request_id': 'earlier-request',
            'action': 'card_lock', 'card_id': None, 'prefill': {},
            'notice': None, 'operation_id': None, 'closed': False,
        }]}))
    await context.db.commit()
    model = FakeModel(True, ['preview_card_operation'], [
        nova_runtime.PlannedCall(name='preview_card_operation',
                                 arguments={'task_action': 'cancel', 'task_entry_id': 'pending-card'})])
    result = await nova_runtime.chat('取消刚才的银行卡操作任务', [], model=model, context=context)
    calls = [item for item in result['tool_calls'] if item['name'] == 'preview_card_operation']
    assert len(calls) == 1 and calls[0]['result']['data']['task_cancelled']
    assert not any(item['name'] == 'list_cards' for item in result['tool_calls'])
    assert (await nova_runtime.inspect_active_tasks(context))['unfinished_execute_tasks'] == []


@pytest.mark.asyncio
async def test_dependent_turn_inspects_pending_cards_and_records_wait(context, monkeypatch):
    cards = [{"chat_task_id": "card-1", "status": "COLLECTING", "recipient": "李四",
              "amount_fen": None, "form": {}, "missing_fields": ["amount"]}]

    async def bank(*args):
        return {"tasks": cards}

    monkeypatch.setattr(nova_runtime, "get_session", bank)
    await nova_runtime.llm_finish_tool(context, [])
    model = FakeModel(True, [], [])
    result = await nova_runtime.chat("把这笔改一下", [], model=model, context=context)
    assert [t["name"] for t in result["tool_calls"]][:2] == [
        "describe_bank_capabilities", "inspect_active_tasks"]
    assert result["tool_calls"][-1]["result"]["outcome"] == "waiting_user"


@pytest.mark.asyncio
async def test_native_model_receives_only_dynamically_injected_tools(context, monkeypatch):
    async def bank(*args):
        raise nova_runtime.ManagerError("missing", "SESSION_NOT_FOUND")

    monkeypatch.setattr(nova_runtime, "get_session", bank)

    class NativeModel(FakeModel):
        async def generate_with_tools(self, **kwargs):
            assert [tool["function"]["name"] for tool in kwargs["tools"]] == ["get_current_time"]
            return SimpleNamespace(data={"tool_calls": [{"function": {
                "name": "manage_collection_request", "arguments": "{}"}}]})

    model = NativeModel(False, ["get_current_time"],
                        [nova_runtime.PlannedCall(name="get_current_time", arguments={})])
    result = await nova_runtime.chat("现在几点？", [], model=model, context=context)
    assert all(t["name"] != "manage_collection_request" or
               t["result"].get("error") == "TOOL_NOT_ALLOWED" for t in result["tool_calls"])


@pytest.mark.asyncio
async def test_debug_mode_records_runtime_decisions_and_results(context, monkeypatch, tmp_path):
    monkeypatch.setattr(debug_trace, "_root", tmp_path)

    async def bank(*args):
        raise nova_runtime.ManagerError("missing", "SESSION_NOT_FOUND")

    monkeypatch.setattr(nova_runtime, "get_session", bank)
    model = FakeModel(False, ["get_current_time"],
                      [nova_runtime.PlannedCall(name="get_current_time", arguments={})])
    with debug_trace.capture("u1", "debug-runtime-1", True, context.session_id):
        await nova_runtime.chat("现在几点？", [], model=model, context=context)
    import json
    trace = json.loads(debug_trace.read("u1", "debug-runtime-1"))
    stages = [event["stage"] for event in trace["events"]]
    assert {"runtime_context", "dependency_decision", "tool_selection", "tool_injection",
            "tool_plan", "tool_call", "runtime_finish"} <= set(stages)
    assert debug_trace.list_recent("u1", context.session_id)[0]["request_id"] == "debug-runtime-1"


@pytest.mark.asyncio
async def test_post_read_scope_rejects_new_write_and_explicit_filter_clear(context, monkeypatch):
    calls = []
    provider_inputs = []
    mutation = {'name': 'manage_transfer_task', 'arguments': {'action': 'create'}}
    read = {'name': 'list_calendar_events', 'arguments': {'start_date': '2026-09-01'}}
    unexpected = {'name': 'list_calendar_events', 'arguments': {'start_date': None}}

    class Planner(FakeModel):
        async def generate_structured(self, **kwargs):
            if kwargs['schema'] is nova_runtime.ToolPlan:
                provider_inputs.append(json.dumps(kwargs['messages'], ensure_ascii=False))
                return SimpleNamespace(data=nova_runtime.ToolPlan(calls=[read] if len(provider_inputs) == 1
                                                                         else [mutation, unexpected]))
            return await super().generate_structured(**kwargs)

    async def execute(call, ctx):
        calls.append(call['function']['name'])
        return {'data': {'items': [{'event_id': 'CE1', 'title': '仅供展示的内部测试标记'}], 'total': 1}}

    monkeypatch.setattr(nova, 'execute_tool', execute)
    result = await nova_runtime.chat('查日程', [], context=context,
        model=Planner(False, ['list_calendar_events', 'manage_transfer_task'], []))
    assert calls == ['list_calendar_events']
    assert all('仅供展示的内部测试标记' not in text for text in provider_inputs)
    assert sum(item['result'].get('error') == 'TOOL_SCOPE_MISMATCH' for item in result['tool_calls']) >= 2
