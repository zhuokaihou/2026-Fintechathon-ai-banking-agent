from dataclasses import replace
import pytest
from backend.app.models.wealth import WealthConversationORM,WealthPlanORM
from backend.app.routers.nova import WealthCardState,WealthViewContext
from backend.app.services.ai import wealth_agent as agent,wealth_steps
from backend.app.services.ai import wealth_cards as agent_wealth_cards
from backend.app.schemas import wealth_agent as wealth_schemas
from backend.app.integrations.wealth_authorization import WealthPolicyError
from backend.app.services.orchestration.wealth.trading import require_no_pending_backtrack
from tests.integration.test_wealth_bank import store
from tests.integration.test_nova_wealth import conversation,context
from tests.integration.test_nova_wealth_cards import fake_model


def data():
    return {'nova_session_id':'NOVA-test-session','context_id':'test','closed':False,
        'command':{'kind':'recommend','category':'bond_fund','products':[{'product_id':'B017','product_version':1,'name':'测试'}],
            'amounts_yuan':['100'],'cash_field':None,'cash_yuan':None},
        'view_context':{'completed_stages':['match','candidates','selected','amounts'],
            'selected_products':[{'product_id':'B017','product_version':1,'name':'测试'}],
            'amounts_yuan':{'B017':'100'}}}


@pytest.mark.asyncio
async def test_natural_backtrack_proposes_then_cancel_or_manual_accept(store,monkeypatch):
    fake_model(monkeypatch,wealth_schemas.WealthIntent(kind='recommend',task_id='NW-step',edit_kind='backtrack',target_stage='candidates'))
    async with store() as db:
        await conversation(db)
        db.add(WealthConversationORM(session_id='NW-step',user_id='U1',version=1,data=data()));await db.commit()
        ctx=replace(context(db),original_message='回到产品选择')
        card=(await agent.manage(wealth_schemas.EmptyArguments(),ctx))['wealth_cards'][0]
        assert card['command']['amounts_yuan']==['100']
        cancelled=(await agent_wealth_cards.save_state(db,'U1',ctx.session_id,'NW-step',card['version'],
            WealthCardState(version=card['version'],backtrack_token=card['pending_backtrack']['token'])))[0]
        assert cancelled['command']['amounts_yuan']==['100'] and not cancelled.get('pending_backtrack')
        row=await agent_wealth_cards.require_card(db,'U1','NW-step');await agent_wealth_cards.propose_backtrack(db,'U1',row,'candidates');await db.commit()
        version=row.version;token=row.data['pending_backtrack']['token']
        accepted=(await agent_wealth_cards.save_state(db,'U1',ctx.session_id,'NW-step',version,
            WealthCardState(version=version,backtrack_token=token,accept_backtrack=True)))[0]
        assert accepted['view_context']['completed_stages']==['match']
        assert accepted['view_context']['amounts_yuan']=={}
        assert accepted['command']['products']==[]
        with pytest.raises(WealthPolicyError):
            await agent_wealth_cards.save_state(db,'U1',ctx.session_id,'NW-step',accepted['version'],
                WealthCardState(version=accepted['version'],backtrack_token=token,accept_backtrack=True))


@pytest.mark.asyncio
async def test_finished_amount_edit_needs_confirmation_but_current_correction_does_not(store,monkeypatch):
    intent=wealth_schemas.WealthIntent(kind='recommend',task_id='NW-step',target_stage='amounts',stage='amounts',amounts_yuan=['200'])
    fake_model(monkeypatch,intent)
    async with store() as db:
        await conversation(db)
        row=WealthConversationORM(session_id='NW-step',user_id='U1',version=1,data=data());db.add(row);await db.commit()
        ctx=replace(context(db),original_message='改成200元')
        card=(await agent.manage(wealth_schemas.EmptyArguments(),ctx))['wealth_cards'][0]
        assert card['pending_backtrack']['stage']=='amounts'
        assert card['command']['amounts_yuan']==['100']
        row=await db.get(WealthConversationORM,'NW-step');reset=data();reset['view_context']['completed_stages']=['match','candidates','selected'];row.data=reset;await db.commit()
        card=(await agent.manage(wealth_schemas.EmptyArguments(),replace(ctx,request_id='current-edit')))['wealth_cards'][0]
        assert not card.get('pending_backtrack') and card['command']['amounts_yuan']==['200']
        # 模型改金额只写进卡片，不自动核对或生成方案。
        assert card['command']['auto_prepare'] is False


@pytest.mark.asyncio
@pytest.mark.parametrize('tracked',[True,False])
async def test_settled_redemption_barrier_survives_new_buy_and_pending_blocks_authority(store,tracked):
    async with store() as db:
        await conversation(db)
        payload=data();payload.update(execution_plan_id='BUY-new',committed_stage_ids=['SELL-paid'] if tracked else [])
        row=WealthConversationORM(session_id='NW-step',user_id='U1',version=1,data=payload);db.add(row)
        db.add_all([WealthPlanORM(plan_id='SELL-paid',user_id='U1',version=1,status='COMPLETED',data={'items':[{'status':'SETTLED'}],'incremental_continuation':{'prepared':{'execution_plan_id':'BUY-new'}}}),
                    WealthPlanORM(plan_id='BUY-new',user_id='U1',version=1,status='AWAITING_CONFIRMATION',data={'items':[]})]);await db.commit()
        with pytest.raises(WealthPolicyError,match='已有成交'):
            await agent_wealth_cards.propose_backtrack(db,'U1',row,'match')
        row.data={**row.data,'pending_backtrack':{'token':'pending'}};await db.commit()
        with pytest.raises(WealthPolicyError) as error:await require_no_pending_backtrack(db,'U1','BUY-new')
        assert error.value.code=='BACKTRACK_PENDING'
        await require_no_pending_backtrack(db,'U2','BUY-new')


def test_dependency_reset_keeps_independent_pool_and_clears_budget():
    value=data();value['command']['kind']='planning';value['command']['cash_yuan']='1000'
    value['view_context'].update(completed_stages=['match','cash_management','stable','growth','selected','budget'],
        cash_yuan='1000',selected_products=[{'product_id':'B017','bucket':'cash_management'},{'product_id':'B018','bucket':'stable'}])
    result=wealth_steps.reset_data(value,'stable')
    assert result['view_context']['completed_stages']==['match','cash_management','growth']
    assert result['view_context']['selected_products']==[{'product_id':'B017','bucket':'cash_management'}]
    assert result['command']['cash_yuan'] is None
    assert value['command']['cash_yuan']=='1000'


@pytest.mark.asyncio
async def test_switching_workflow_closes_card_and_opens_the_other_card(store):
    from pydantic import ValidationError
    with pytest.raises(ValidationError):
        WealthViewContext(version=1,workflow='planning')
    async with store() as db:
        await conversation(db)
        value=data();value['request_id']='request-1'
        db.add(WealthConversationORM(session_id='NW-switch',user_id='U1',version=1,data=value));await db.commit()
        cards=await agent_wealth_cards.save_state(db,'U1','NOVA-test-session','NW-switch',1,
                                                  WealthCardState(version=1,switch_to='planning'))
        old=next(card for card in cards if card['task_id']=='NW-switch')
        new=next(card for card in cards if card['task_id']==old['switched_to'])
        assert old['closed'] and old['command']['kind']=='recommend'
        assert not new['closed'] and new['command']['kind']=='planning' and new['command']['products']==[]
        assert new['switched_from']=='NW-switch' and new['request_id']=='request-1' and new['context_id']=='test'
        # 规划卡不能再改成规划；已关闭的旧卡不能再切换。
        with pytest.raises(WealthPolicyError):
            await agent_wealth_cards.save_state(db,'U1','NOVA-test-session',new['task_id'],1,
                                                WealthCardState(version=1,switch_to='planning'))
        await db.rollback()
        with pytest.raises(WealthPolicyError):
            await agent_wealth_cards.save_state(db,'U1','NOVA-test-session','NW-switch',2,
                                                WealthCardState(version=2,switch_to='planning'))
        await db.rollback()
        back=await agent_wealth_cards.save_state(db,'U1','NOVA-test-session',new['task_id'],1,
                                                 WealthCardState(version=1,switch_to='recommend'))
        assert any(card['command']['kind']=='recommend' and card.get('switched_from')==new['task_id'] for card in back)


@pytest.mark.asyncio
async def test_card_with_execution_plan_cannot_switch_workflow(store):
    async with store() as db:
        await conversation(db)
        value=data();value['execution_plan_id']='PLAN-1'
        db.add(WealthConversationORM(session_id='NW-plan',user_id='U1',version=1,data=value));await db.commit()
        with pytest.raises(WealthPolicyError, match='已有交易方案'):
            await agent_wealth_cards.save_state(db,'U1','NOVA-test-session','NW-plan',1,
                                                WealthCardState(version=1,switch_to='planning'))


def test_wealth_view_rejects_invalid_risk_answer_draft():
    from pydantic import ValidationError
    assert WealthViewContext(version=1,risk_answers={'payment':2}).risk_answers=={'payment':2}
    for answers in ({'unknown':1},{'payment':4},{'payment':True}):
        with pytest.raises(ValidationError):WealthViewContext(version=1,risk_answers=answers)


@pytest.mark.asyncio
@pytest.mark.parametrize('kind,target,expected',[('planning','trade','allocation'),('recommend','trade','purchase_review'),('redeem','trade','redemption_input'),('purchase','candidates','match')])
async def test_generated_confirmation_backtrack_reopens_preparation_instead_of_empty_step(store,kind,target,expected):
    async with store() as db:
        await conversation(db)
        payload=data();payload['command']['kind']=kind
        if kind=='purchase':payload['command']['category']=None
        row=WealthConversationORM(session_id='NW-step',user_id='U1',version=1,data=payload);db.add(row);await db.commit()
        await agent_wealth_cards.propose_backtrack(db,'U1',row,target)
        assert row.data['pending_backtrack']['stage']==expected
        reset=wealth_steps.reset_data(row.data,expected)
        assert reset['reopen_stage']==expected
        assert expected not in reset['view_context']['completed_stages']


@pytest.mark.asyncio
async def test_card_reports_whether_its_execution_plan_was_submitted(store):
    async with store() as db:
        await conversation(db)
        db.add_all([WealthPlanORM(plan_id='PLAN-draft',user_id='U1',version=1,status='AWAITING_CONFIRMATION',
                                  data={'items':[{'status':'AWAITING_CONFIRMATION'}]}),
                    WealthPlanORM(plan_id='PLAN-paid',user_id='U1',version=1,status='COMPLETED',
                                  data={'items':[{'status':'SETTLED'}]})])
        for task_id,plan_id in (('NW-draft','PLAN-draft'),('NW-paid','PLAN-paid')):
            value=data();value['execution_plan_id']=plan_id
            db.add(WealthConversationORM(session_id=task_id,user_id='U1',version=1,data=value))
        await db.commit()
        cards={card['task_id']:card for card in await agent_wealth_cards.cards(db,'U1','NOVA-test-session')}
        assert cards['NW-draft']['execution_submitted'] is False
        assert cards['NW-paid']['execution_submitted'] is True


def test_redemption_has_separate_holdings_and_quantity_steps():
    from backend.app.services.ai.task_cards.wealth import card_view
    assert wealth_steps.sequence('redeem') == ['holdings', 'redemption_input', 'trade']
    value = {'nova_session_id': 'NOVA-test-session', 'closed': False,
             'command': {'kind': 'redeem', 'products': [{'product_id': 'B017', 'product_version': 1, 'name': '测试'}]},
             'view_context': {'completed_stages': ['holdings', 'redemption_input'],
                              'selected_products': [{'product_id': 'B017', 'product_version': 1, 'name': '测试'}],
                              'redemption_inputs': {'P1': {'product_id': 'B017', 'name': '测试', 'mode': 'units',
                                                           'value': '10', 'redemption': 'standard'}}}}
    view = WealthViewContext(version=1, redemption_inputs=value['view_context']['redemption_inputs'])
    assert view.redemption_inputs['P1']['value'] == '10'
    card = card_view({'task_id': 'NW-r', 'version': 1, **value})
    # 模型读到“填写赎回数量”页上的输入；查看持仓详情只是界面按钮，不在卡片状态里。
    assert card['fields']['holding_inputs'] == [
        {'position_key':'P1','product_id':'B017','name':'测试','mode':'units','value':'10'},
    ]
    assert '详情' not in str(card['options'])
    # 回到“勾选持仓”：已选持仓和赎回输入都重新填写。
    result = wealth_steps.reset_data(value, 'holdings')
    assert result['view_context']['selected_products'] == [] and result['view_context']['redemption_inputs'] == {}
    assert result['view_context']['completed_stages'] == []
